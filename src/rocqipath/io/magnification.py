"""Magnification and pixel-size arithmetic, without touching any file.

RocqiPath describes zoom as an objective magnification (for example 20x), not
as a pyramid-level number. Pyramid levels are slide-specific: level 1 may mean
10x on one scanner and 40x on another. This module answers three questions:

* `objective_magnification_from_properties`: what magnification does the slide
  metadata state?
* `resolve_mpp`: how large is a level-0 pixel in micrometres, and can the
  recorded value be trusted? `slide_mpp` asks this of a slide's metadata.
* `build_magnification_plan`: which pyramid level is closest to the wanted
  magnification, and what resize makes it exact?

`rocqipath.io.slide` applies them to real slides.

"""

from __future__ import annotations

from dataclasses import dataclass
from math import isclose, isfinite, log
from typing import Any, Mapping, Optional, Sequence, Tuple

__all__ = [
    "DEFAULT_TARGET_MAGNIFICATION",
    "MagnificationPlan",
    "build_magnification_plan",
    "objective_magnification_from_properties",
    "resolve_mpp",
    "slide_mpp",
]

DEFAULT_TARGET_MAGNIFICATION = 20.0

_MPP_AT_40X = 0.2528  # Aperio AT2; other 40x scanners are within about 10 %

_OBJECTIVE_KEYS = (
    "openslide.objective-power",
    "aperio.AppMag",
    "hamamatsu.SourceLens",
    "objective-power",
    "objective_power",
)


def _positive_float(value: Any) -> Optional[float]:
    """Return ``value`` as a positive finite float, otherwise ``None``."""
    if value is None:
        return None
    try:
        parsed = float(str(value).strip().rstrip("xX"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 and isfinite(parsed) else None


def objective_magnification_from_properties(properties: Mapping[str, Any]) -> Tuple[float, str]:
    """Resolve the level-0 objective magnification from slide metadata.

    Args:
        properties (Mapping[str, Any]):
            OpenSlide- or libvips-style metadata mapping.

    Returns:
        tuple:
            ``(magnification, source_key)``; ``source_key`` is the metadata key
            that was used.

    Raises:
        ValueError:
            If no known key gives a positive number.

    """
    for key in _OBJECTIVE_KEYS:
        value = _positive_float(properties.get(key))

        if value is not None:
            return value, key

    raise ValueError(
        "The slide metadata states no objective magnification."
    )


def resolve_mpp(mpp_x: Any, mpp_y: Any, base_magnification: float) -> Tuple[float, float, str]:
    """Return a trustworthy level-0 pixel size in micrometres.

    Pixel size (micrometres per pixel, MPP) turns pixel counts into areas and
    densities, so a wrong value silently ruins both. Files written without a
    resolution often read as 1000 um/px. The recorded value is therefore used
    only when both axes are within a factor of two of what the objective
    implies (0.2528 um/px at 40x, 0.5056 at 20x). Otherwise that implied value
    is returned.

    Args:
        mpp_x (Any):
            Recorded horizontal pixel size at level 0; ``None`` when absent.
        mpp_y (Any):
            Recorded vertical pixel size at level 0; ``None`` when absent.
        base_magnification (float):
            Objective magnification of level 0.

    Returns:
        tuple:
            ``(mpp_x, mpp_y, source)`` where ``source`` is ``"metadata"`` or
            ``"magnification"``.

    Examples:
        >>> resolve_mpp("0.5", "0.5", 20)
        (0.5, 0.5, 'metadata')
        >>> resolve_mpp(1000, 1000, 20)
        (0.5056, 0.5056, 'magnification')

    """
    expected = _MPP_AT_40X * 40.0 / base_magnification
    x, y = _positive_float(mpp_x), _positive_float(mpp_y)
    if x and y and all(expected / 2 <= value <= expected * 2 for value in (x, y)):
        return x, y, "metadata"
    return expected, expected, "magnification"


def slide_mpp(properties: Mapping[str, Any], base_magnification: float) -> Tuple[float, float, str]:
    """Return a trustworthy level-0 pixel size from slide metadata.

    A slide that records the wrong objective usually records the wrong pixel
    size as well. When ``base_magnification`` differs by more than 1 % from the
    objective in the metadata, because the user corrected it, the recorded
    pixel size is therefore ignored. Otherwise, and when no objective is
    recorded, `resolve_mpp` decides.

    Args:
        properties (Mapping[str, Any]):
            Slide metadata with ``openslide.mpp-x`` and ``openslide.mpp-y``.
        base_magnification (float):
            Objective magnification of level 0 that is in use.

    Returns:
        tuple:
            ``(mpp_x, mpp_y, source)`` as returned by `resolve_mpp`.

    Examples:
        >>> scan = {"openslide.objective-power": "40", "openslide.mpp-x": "0.263", "openslide.mpp-y": "0.263"}
        >>> slide_mpp(scan, 40)
        (0.263, 0.263, 'metadata')
        >>> slide_mpp(scan, 20)
        (0.5056, 0.5056, 'magnification')

    """
    try:
        objective, _ = objective_magnification_from_properties(properties)
    except ValueError:
        objective = base_magnification
    if not isclose(objective, base_magnification, rel_tol=0.01):
        return resolve_mpp(None, None, base_magnification)
    return resolve_mpp(
        properties.get("openslide.mpp-x"), properties.get("openslide.mpp-y"), base_magnification
    )


@dataclass(frozen=True)
class MagnificationPlan:
    """Which pyramid level to read, and how to resize it, for one magnification.

    Args:
        base_magnification (float):
            Objective magnification of level 0.
        target_magnification (float):
            Magnification of the pixels returned to the caller.
        level (int):
            Pyramid level whose magnification is closest to the target.
        level_downsample (float):
            Level-0 pixels per pixel of that level, along one axis.
        native_magnification (float):
            Magnification of that level.
        resize_factor (float):
            Factor from that level to the target; below one shrinks, above one
            enlarges.

    """

    base_magnification: float
    target_magnification: float
    level: int
    level_downsample: float
    native_magnification: float
    resize_factor: float

    @property
    def level0_per_target_pixel(self) -> float:
        """Number of level-0 pixels represented by one output pixel."""
        return self.base_magnification / self.target_magnification

    def target_dimensions(self, level0_dimensions: Tuple[int, int]) -> Tuple[int, int]:
        """Convert level-0 ``(width, height)`` to exact target dimensions.

        Args:
            level0_dimensions (Tuple[int, int]):
                Level-0 ``(width, height)``.

        Returns:
            Tuple[int, int]:
                ``(width, height)`` at the target magnification, each at least 1.

        """
        scale = self.target_magnification / self.base_magnification
        return tuple(max(1, int(round(v * scale))) for v in level0_dimensions)  # type: ignore[return-value]

    def target_to_level0(self, location: Tuple[int, int]) -> Tuple[int, int]:
        """Map an output-grid location to level-0 OpenSlide coordinates.

        Args:
            location (Tuple[int, int]):
                ``(x, y)`` on the target-magnification grid.

        Returns:
            Tuple[int, int]:
                ``(x, y)`` in level-0 pixels, rounded.

        """
        scale = self.level0_per_target_pixel
        return int(round(location[0] * scale)), int(round(location[1] * scale))

    def native_read_size(self, output_size: Tuple[int, int]) -> Tuple[int, int]:
        """Return native-level pixels needed before exact-scale resizing.

        Args:
            output_size (Tuple[int, int]):
                Wanted ``(width, height)`` at the target magnification.

        Returns:
            Tuple[int, int]:
                ``(width, height)`` to read from the chosen level, each at least 1.

        """
        scale = self.native_magnification / self.target_magnification
        return tuple(max(1, int(round(v * scale))) for v in output_size)  # type: ignore[return-value]


def build_magnification_plan(
    base_magnification: float,
    target_magnification: float = DEFAULT_TARGET_MAGNIFICATION,
    level_downsamples: Sequence[float] = (1.0,),
) -> MagnificationPlan:
    """Select the native pyramid level closest to ``target_magnification``.

    The comparison uses log-distance, making 10x versus 20x as distant as 20x
    versus 40x.  A final resize factor is retained so output is exactly the
    requested zoom even when a scanner pyramid lacks a matching native level.

    Args:
        base_magnification (float):
            Objective magnification of level 0. Must be positive.
        target_magnification (float):
            Wanted magnification; may not exceed ``base_magnification``.
        level_downsamples (Sequence[float]):
            Downsample factor of each pyramid level, all positive.

    Returns:
        MagnificationPlan:
            The plan: chosen level, its downsample and native magnification, and the
            resize factor that reaches the target exactly.

    Raises:
        ValueError:
            If a magnification or downsample is not a positive number, or if
            the target exceeds level 0 (enlarging would invent detail).

    Examples:
        >>> plan = build_magnification_plan(40, 20, [1, 4, 16])
        >>> plan.level, plan.resize_factor
        (0, 0.5)

    """
    base = _positive_float(base_magnification)
    target = _positive_float(target_magnification)
    if base is None or target is None:
        raise ValueError("base_magnification and target_magnification must be > 0")
    if target > base:
        raise ValueError(
            f"target_magnification ({target:g}x) cannot exceed the slide's "
            f"level-0 magnification ({base:g}x)."
        )
    downsamples = [_positive_float(v) for v in level_downsamples]
    if not downsamples or any(v is None for v in downsamples):
        raise ValueError("level_downsamples must contain positive finite values")
    native = [base / float(ds) for ds in downsamples]
    level = min(range(len(native)), key=lambda i: abs(log(native[i] / target)))
    native_mag = native[level]
    return MagnificationPlan(
        base_magnification=base,
        target_magnification=target,
        level=level,
        level_downsample=float(downsamples[level]),
        native_magnification=native_mag,
        resize_factor=target / native_mag,
    )
