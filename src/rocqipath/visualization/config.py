"""Settings for the ``compare`` and ``overlay_markers`` workflows.

`CompareConfig` sets up side-by-side figures. `OverlayConfig` sets up marker
overlays; it holds one `MarkerProfile` per stain and one `OverlayCombo` per
figure to draw. Colors are RGB; hue and saturation use OpenCV's 8-bit HSV
scale, where hue runs from 0 to 179 (half the usual degrees).

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple

from rocqipath.utils.exceptions import ConfigurationError
from rocqipath._internal.validation import require

from rocqipath._internal.base_config import ADVANCED, BaseConfig

BASE_RENDER_MODES = frozenset({"mask", "original"})
PLOT_MODES = frozenset({"grid", "composite", "both"})


@dataclass
class MarkerProfile(BaseConfig):
    """Say how one marker is found on a patch and how it is painted.

    A pixel belongs to the marker when its hue lies in ``hue_range`` and its
    saturation is at least ``sat_min``; the paler part of these pixels is then
    dropped with an Otsu threshold, separately for each patch.

    Args:
        color (tuple of int):
            RGB color the marker is painted in, each value 0 to 255.
        label (str):
            Panel title in grid figures. Default: the marker's key.
        hue_range (tuple of int):
            Lowest and highest hue that belong to the stain, both included, on
            OpenCV's 0 to 179 scale. The default ``(5, 20)`` is brown (DAB).
            Use ``(110, 179)`` for H&E, ``(110, 145)`` for the blue-violet of
            hematoxylin. A range cannot wrap around from 179 to 0.
        sat_min (int):
            Smallest saturation, 0 to 255, default 30. Raise it to drop pale
            background, lower it to keep faint stain.

    Raises:
        ConfigurationError:
            If a value lies outside its range.

    Examples:
        >>> MarkerProfile(color=(0, 0, 255), hue_range=(110, 179)).sat_min
        30

    """

    color: Tuple[int, int, int]
    label: Optional[str] = None
    hue_range: Tuple[int, int] = (5, 20)
    sat_min: int = 30

    def __post_init__(self) -> None:
        """Validate marker detection and color parameters."""
        require(
            len(self.color) == 3 and all(0 <= channel <= 255 for channel in self.color),
            f"color must be an (R, G, B) tuple with each value in [0, 255]; got {self.color}",
            exception_type=ConfigurationError,
        )
        low, high = self.hue_range
        require(
            0 <= low <= high <= 179,
            "hue_range must satisfy 0 <= low <= high <= 179 (OpenCV hue "
            f"convention); got {self.hue_range}",
            exception_type=ConfigurationError,
        )
        require(
            0 <= self.sat_min <= 255,
            f"sat_min must be in [0, 255]; got {self.sat_min}",
            exception_type=ConfigurationError,
        )


@dataclass
class OverlayCombo(BaseConfig):
    """Name the markers of one overlay figure.

    Args:
        base (str):
            Marker key of the bottom layer.
        overlays (list of str):
            Marker keys painted over the base, in this order; a later marker
            hides earlier ones where they coincide. At least one.

    Raises:
        ConfigurationError:
            If ``overlays`` is empty.

    """

    base: str
    overlays: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Require at least one overlay marker."""
        require(
            bool(self.overlays),
            "OverlayCombo.overlays must be a non-empty list of marker keys.",
            exception_type=ConfigurationError,
        )


@dataclass
class OverlayConfig(BaseConfig):
    """Settings for `rocqipath.overlay_markers`.

    Each case folder holds one subfolder of patches per marker, with the
    same patch filenames in each. Every marker is converted to a colored
    mask and layered over a base marker to show co-localization.

    ``markers`` and ``combinations`` have no defaults because they depend
    on your stains; see the example below.

    Args:
        markers (dict):
            Marker keys mapped to `MarkerProfile` values. A key names the
            marker's subfolder, in any letter case.
        combinations (list of OverlayCombo):
            Which marker lies under which; each gives its own figures.
        base_render_mode ({"mask", "original"}):
            Show the base as its colored mask on black (``mask``, the default)
            or as the original patch.
        plot_mode ({"composite", "grid", "both"}):
            Save the overlay alone (``composite``, the default), all masks next
            to the overlay (``grid``), or both.
        patches_per_case (int):
            Largest number of patches drawn per case, chosen at random but the
            same in every run. 0, the default, draws all.
        max_workers (int):
            Number of cases processed at the same time, default 1.
        dpi (int):
            Figure resolution in dots per inch, default 300. A composite is 6
            inches wide.
        show_plot (bool):
            Also open each figure in a window (needs ``max_workers=1``).
        skip_existing (bool):
            Keep figures that were drawn from the same files with the same
            settings. ``False`` draws everything again. Default ``True``.

    Raises:
        ConfigurationError:
            If a combination names an unknown marker or a value is out of
            range.

    Examples:
        >>> cfg = OverlayConfig(
        ...     markers={
        ...         "he": MarkerProfile(color=(0, 0, 255), hue_range=(110, 179)),
        ...         "cd8": MarkerProfile(color=(255, 0, 0)),
        ...     },
        ...     combinations=[OverlayCombo(base="he", overlays=["cd8"])],
        ... )
        >>> cfg.markers["he"].label
        'he'

    """

    markers: Dict[str, MarkerProfile]
    combinations: List[OverlayCombo]
    base_render_mode: Literal["mask", "original"] = "mask"
    plot_mode: Literal["composite", "grid", "both"] = "composite"
    show_plot: bool = False
    dpi: int = 300
    patches_per_case: int = 0
    skip_existing: bool = True
    max_workers: int = 1

    def __post_init__(self) -> None:
        """Validate marker references, output modes, and execution limits."""
        require(
            bool(self.markers),
            "markers must be a non-empty dict of MarkerProfile.",
            exception_type=ConfigurationError,
        )
        require(
            self.base_render_mode in BASE_RENDER_MODES,
            f"base_render_mode must be one of {sorted(BASE_RENDER_MODES)}; "
            f"got {self.base_render_mode!r}",
            exception_type=ConfigurationError,
        )
        require(
            self.plot_mode in PLOT_MODES,
            f"plot_mode must be one of {sorted(PLOT_MODES)}; got {self.plot_mode!r}",
            exception_type=ConfigurationError,
        )
        require(
            self.dpi > 0,
            f"dpi must be > 0; got {self.dpi}",
            exception_type=ConfigurationError,
        )
        require(
            self.patches_per_case >= 0,
            f"patches_per_case must be >= 0; got {self.patches_per_case}",
            exception_type=ConfigurationError,
        )
        require(
            self.max_workers >= 1,
            f"max_workers must be >= 1; got {self.max_workers}",
            exception_type=ConfigurationError,
        )
        require(
            bool(self.combinations),
            "combinations must be a non-empty list of OverlayCombo.",
            exception_type=ConfigurationError,
        )
        for combo in self.combinations:
            require(
                combo.base in self.markers,
                f"OverlayCombo.base {combo.base!r} not found in markers: {sorted(self.markers)}",
                exception_type=ConfigurationError,
            )
            for overlay in combo.overlays:
                require(
                    overlay in self.markers,
                    f"OverlayCombo overlay {overlay!r} not found in markers: "
                    f"{sorted(self.markers)}",
                    exception_type=ConfigurationError,
                )
        for key, profile in self.markers.items():
            if not profile.label:
                profile.label = key

    @classmethod
    def from_dict(
        cls,
        values: Mapping[str, Any],
    ) -> "OverlayConfig":
        """Build a config from plain dicts, e.g. a TOML or JSON file.

        Args:
            values (Mapping[str, Any]):
                Field names and values. Plain dicts inside ``markers`` and
                ``combinations`` become `MarkerProfile` and `OverlayCombo`.

        Returns:
            OverlayConfig:
                The validated config.

        Raises:
            TypeError:
                If a field name is unknown.
            ConfigurationError:
                If a value is invalid.

        """
        payload = dict(values)
        payload["markers"] = {
            key: (value if isinstance(value, MarkerProfile) else MarkerProfile.from_dict(value))
            for key, value in payload["markers"].items()
        }
        payload["combinations"] = [
            value if isinstance(value, OverlayCombo) else OverlayCombo.from_dict(value)
            for value in payload["combinations"]
        ]
        return cls(**payload)


#: Named zoom levels mapped to square crop edges in source pixels.
ZOOM_EDGES = {"40x": 512, "20x": 1000, "10x": 2000, "5x": 4000}
#: Named anchors for fixed-position comparison crops.
COMPARE_REGIONS = ("center", "top_left", "top_right", "bottom_left", "bottom_right")


@dataclass
class CompareConfig(BaseConfig):
    """Settings for `rocqipath.compare`.

    Builds publication figures showing an H&E slide, its ground-truth IHC
    and a predicted IHC side by side: one full view plus zoomed crops at
    fixed anchors and, optionally, random tissue regions.

    Args:
        title_reference (str):
            Title of the H&E panel.
        title_truth (str):
            Title of the ground-truth IHC panel.
        title_prediction (str):
            Title of the predicted IHC panel.
        dpi (int):
            Figure resolution in dots per inch, default 600. Each panel is 6.5
            inches wide, so 600 gives about 3900 pixels per panel.
        regions (list of str):
            Fixed crop anchors: any of ``center``, ``top_left``, ``top_right``,
            ``bottom_left``, ``bottom_right``; default all. The crop moves
            towards the center if there is no tissue at the anchor.
        zooms (list of str):
            Crop sizes, as names (``40x`` = 512 px, ``20x`` = 1000 px,
            ``10x`` = 2000 px, ``5x`` = 4000 px) or ``label:edge`` pairs such as
            ``detail:256``. The names assume images at 40x; they set the size of
            the square in image pixels and do not rescale anything.
        random_rois (int):
            Random tissue crops per zoom level, 0 to 10. Zero, the default,
            disables them.
        roi_seed (int):
            Seed for choosing random crops, default 42; saved next to the
            figures. The same H&E, zooms and seed give the same crops.
        scale_bars (bool):
            Draw scale bars on crops. Needs ``mpp``. Default ``False``.
        mpp (float, optional):
            Micrometres per pixel of the input images. Required for scale
            bars; without it no bars are drawn.
        figure_name (str):
            File name of the full-view figure, default ``comparison.png``. Crop
            names derive from it and its suffix sets the format of all figures.
            Only PNG figures are kept on a second run; others are redrawn.

    Raises:
        ValueError:
            If a region or zoom is unknown, ``random_rois`` is outside 0 to 10,
            or ``dpi`` or ``mpp`` is not positive.

    Examples:
        >>> CompareConfig(zooms=["20x", "detail:256"]).zoom_sizes()
        [('20x', 1000), ('detail', 256)]

    """

    title_reference: str = "H&E"
    title_truth: str = "Ground Truth IHC"
    title_prediction: str = "Predicted IHC"
    dpi: int = 600
    regions: List[str] = field(default_factory=lambda: list(COMPARE_REGIONS))
    zooms: List[str] = field(default_factory=lambda: list(ZOOM_EDGES))
    random_rois: int = 0
    roi_seed: int = field(default=42, metadata=ADVANCED)
    scale_bars: bool = False
    mpp: Optional[float] = field(default=None, metadata=ADVANCED)
    figure_name: str = field(default="comparison.png", metadata=ADVANCED)

    def __post_init__(self) -> None:
        """Validate anchors, zoom names and the random-crop count."""
        unknown = [region for region in self.regions if region not in COMPARE_REGIONS]
        require(not unknown, f"Unknown region(s) {unknown}; choose from {list(COMPARE_REGIONS)}")
        self.zoom_sizes()
        require(0 <= self.random_rois <= 10, "random_rois must be between 0 and 10")
        require(self.dpi > 0, f"dpi must be > 0; got {self.dpi}")
        require(self.mpp is None or self.mpp > 0, f"mpp must be > 0; got {self.mpp}")

    def zoom_sizes(self) -> List[Tuple[str, int]]:
        """Return ``(label, edge)`` pairs for `zooms`.

        Returns:
            List[Tuple[str, int]]:
                ``(label, edge)`` per zoom, the edge in image pixels. Different
                sizes under one label become ``label-edge``, so that each has
                its own files; repeated entries are dropped.

        Raises:
            ValueError:
                If an entry is neither a known name nor ``label:edge`` with a
                positive whole number.

        """
        sizes = []
        for zoom in self.zooms:
            label, _, edge = str(zoom).partition(":")
            if edge:
                require(edge.isdigit() and int(edge) > 0, f"Invalid zoom {zoom!r}")
                sizes.append((label, int(edge)))
            else:
                require(label in ZOOM_EDGES, f"Unknown zoom {zoom!r}; use {list(ZOOM_EDGES)} or label:edge")
                sizes.append((label, ZOOM_EDGES[label]))
        sizes = list(dict.fromkeys(sizes))
        labels = [label for label, _edge in sizes]
        return [
            (label if labels.count(label) == 1 else f"{label}-{edge}", edge) for label, edge in sizes
        ]


__all__ = ["COMPARE_REGIONS", "CompareConfig", "MarkerProfile", "OverlayCombo", "OverlayConfig", "ZOOM_EDGES"]
