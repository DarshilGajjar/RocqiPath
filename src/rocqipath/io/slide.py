"""Open slides, resolve their scale, and read them at an exact magnification.

Every workflow needs two facts about a slide before it can use its pixels: the
objective magnification of the full-resolution image (level 0) and the size of
one pixel in micrometres (MPP). This module is the one place that decides both.

The magnification is taken from the first source that knows it:

1. the workflow setting (``source_magnification``), logged as a warning when
   the slide itself says something else;
2. the scanner metadata stored in the slide;
3. the RocqiPath manifest written beside a generated image
   (``<image>_manifest.json``, key ``output_magnification``), which is how the
   output of one workflow can be opened by the next without extra settings;
4. the magnification recorded on the input item of an earlier result.

When none of them knows, a ``ValueError`` is raised. No default is assumed,
because a wrong magnification changes every area and density.

`SlideReader` then reads pixels. Two coordinate grids are involved: *level 0*
(full resolution, where OpenSlide positions are given) and the *target grid*
(pixels at the magnification asked for). Callers of
`SlideReader.read_at_magnification` only use the target grid.

Scanners leave parts of a slide that were never scanned transparent. Those
parts are returned white, like empty glass, so they are not taken for tissue.

"""

from __future__ import annotations

import json
from math import isclose
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Mapping, NamedTuple, Optional, Tuple, Union

from rocqipath._internal.logging import logger
from rocqipath.io.magnification import (
    MagnificationPlan,
    _positive_float,
    build_magnification_plan,
    objective_magnification_from_properties,
    slide_mpp,
)

if TYPE_CHECKING:
    from PIL.Image import Image as PILImage


def image_base_name(path: Path) -> str:
    """Return a filename without ordinary or compound image suffixes.

    Args:
        path (Path):
            Image path.

    Returns:
        str:
            The file name without ``.ome.tiff`` / ``.ome.tif`` or its last suffix.

    """
    name = path.name
    lowered = name.lower()

    compound_suffixes = (
        ".ome.tiff",
        ".ome.tif",
    )

    for suffix in compound_suffixes:
        if lowered.endswith(suffix):
            return name[: -len(suffix)]

    return path.stem


def _manifest_magnification(path: Path) -> Optional[float]:
    """Read the magnification RocqiPath recorded beside a generated image.

    Args:
        path (Path):
            Image whose sidecar is wanted. ``<name>_manifest.json`` is tried
            without and with the ``.ome`` part of the name, then
            ``manifest.json`` in the same folder.

    Returns:
        float or None:
            The first valid ``output_magnification``, or ``None``.

    """
    for name in (f"{image_base_name(path)}_manifest.json", f"{path.stem}_manifest.json", "manifest.json"):
        try:
            payload = json.loads(path.with_name(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        value = _positive_float(payload.get("output_magnification")) if isinstance(payload, dict) else None
        if value is not None:
            return value
    return None


def slide_magnification(
    path: Union[str, Path],
    properties: Mapping[str, Any],
    source_magnification: Optional[float] = None,
    item_magnification: Optional[float] = None,
) -> Tuple[float, str]:
    """Decide the level-0 magnification of a slide.

    The order is: the explicit setting, the slide metadata, the RocqiPath
    manifest beside the file, the input item. A warning is logged when the
    explicit setting differs by more than 1 % from what the file says, since
    one setting applied to a mixed folder silently rescales some slides.

    Args:
        path (str or pathlib.Path):
            Slide file; its folder is searched for a manifest.
        properties (Mapping[str, Any]):
            OpenSlide- or libvips-style slide metadata.
        source_magnification (float, optional):
            Magnification set by the user. Wins over everything else.
        item_magnification (float, optional):
            Magnification recorded on the input `rocqipath.Item`. Used last.

    Returns:
        tuple:
            ``(magnification, source)``. ``source`` is ``"override"``, the
            metadata key that was used, ``"manifest"`` or ``"input item"``.

    Raises:
        ValueError:
            If no source knows the magnification.

    Examples:
        >>> slide_magnification("a.svs", {"openslide.objective-power": "40"})
        (40.0, 'openslide.objective-power')

    """
    try:
        known: Optional[Tuple[float, str]] = objective_magnification_from_properties(properties)
    except ValueError:
        recorded = _manifest_magnification(Path(path))
        known = (recorded, "manifest") if recorded else None
    explicit = _positive_float(source_magnification)
    if explicit is not None:
        if known and not isclose(known[0], explicit, rel_tol=0.01):
            logger.warning(
                f"{Path(path).name}: using the magnification you set ({explicit:g}x), but the "
                f"file says {known[0]:g}x ({known[1]})"
            )
        return explicit, "override"
    if known:
        return known
    item = _positive_float(item_magnification)
    if item is not None:
        return item, "input item"
    raise ValueError(
        f"The magnification of {Path(path).name} is unknown: the slide has no objective "
        "metadata and no RocqiPath manifest beside it. Set the magnification it was "
        "scanned at, for example source_magnification=40"
    )


class SlideCalibration(NamedTuple):
    """Physical scale of a slide's level-0 pixels.

    Args:
        magnification (float):
            Objective magnification of level 0.
        magnification_source (str):
            Where it came from; see `slide_magnification`.
        mpp_x (float):
            Horizontal pixel size at level 0 in micrometres.
        mpp_y (float):
            Vertical pixel size at level 0 in micrometres.
        mpp_source (str):
            ``"metadata"`` when the slide's own pixel size was plausible,
            ``"magnification"`` when it was derived from the magnification.

    """

    magnification: float
    magnification_source: str
    mpp_x: float
    mpp_y: float
    mpp_source: str


def slide_calibration(
    path: Union[str, Path],
    source_magnification: Optional[float] = None,
    item_magnification: Optional[float] = None,
) -> SlideCalibration:
    """Read the magnification and pixel size of a slide without reading pixels.

    OpenSlide metadata is used when OpenSlide can open the file. Other images
    are opened with libvips, whose resolution tag gives the pixel size. The
    pixel size is checked against the magnification with
    `rocqipath.io.magnification.slide_mpp`.

    Args:
        path (str or pathlib.Path):
            Slide or image file.
        source_magnification (float, optional):
            Magnification set by the user; wins over the metadata.
        item_magnification (float, optional):
            Magnification recorded on the input item; used last.

    Returns:
        SlideCalibration:
            Magnification and pixel size, each with its source.

    Raises:
        ValueError:
            If the magnification is unknown.

    """
    try:
        import openslide

        with openslide.OpenSlide(str(path)) as slide:
            properties = dict(slide.properties)
    except Exception:  # OpenSlide missing, or a plain image it does not read
        import pyvips

        from rocqipath.io.vips import vips_properties

        image = pyvips.Image.new_from_file(str(path))
        properties = vips_properties(image)
        properties["openslide.mpp-x"] = 1000.0 / image.xres
        properties["openslide.mpp-y"] = 1000.0 / image.yres
    magnification, source = slide_magnification(
        path, properties, source_magnification, item_magnification
    )
    return SlideCalibration(magnification, source, *slide_mpp(properties, magnification))


def _on_white(image: "PILImage") -> "PILImage":
    """Paint the transparent parts of an RGBA image white; keep the rest as is."""
    from PIL import Image

    if image.getextrema()[3][0] == 255:
        return image
    white = Image.new("RGBA", image.size, (255, 255, 255, 255))
    white.alpha_composite(image)
    return white


class SlideReader:
    """Read a slide at an exact magnification, whatever its pyramid looks like.

    OpenSlide is used when it can open the file. Other images (PNG, JPEG,
    plain TIFF) are loaded whole into memory with Pillow, so large slides
    should be tiled TIFFs or scanner files.

    Call `configure_magnification` before `read_at_magnification`. Close the
    reader when done, or use it in a ``with`` block.

    Args:
        path (str):
            Slide or image file.

    Attributes:
        path (str):
            The file that was opened.
        plan (MagnificationPlan or None):
            Read plan set by `configure_magnification`.

    Examples:
        >>> with SlideReader("slide.svs") as slide:  # doctest: +SKIP
        ...     _ = slide.configure_magnification(20)
        ...     tile = slide.read_at_magnification((0, 0), (512, 512))

    """

    def __init__(self, path: str) -> None:
        """Open ``path`` with OpenSlide when possible, otherwise PIL."""
        self.path = str(Path(path))
        self._slide = None
        self._pil = None
        try:
            import openslide
        except (ImportError, OSError):  # optional WSI backend
            openslide = None
        if openslide is not None:
            try:
                self._slide = openslide.OpenSlide(self.path)
            except Exception:
                pass
        if self._slide is None:
            from PIL import Image

            from rocqipath.io.images import large_images

            with large_images(), Image.open(self.path) as image:
                self._pil = _on_white(image.convert("RGBA"))
        self.plan: Optional[MagnificationPlan] = None

    @property
    def dimensions(self) -> Tuple[int, int]:
        """Level-0 ``(width, height)``."""
        return self._slide.dimensions if self._slide is not None else self._pil.size

    @property
    def properties(self) -> Dict[str, Any]:
        """Slide metadata, empty for PIL-backed files."""
        return dict(self._slide.properties) if self._slide is not None else {}

    @property
    def level_downsamples(self) -> Tuple[float, ...]:
        """Native pyramid downsample factors."""
        if self._slide is None:
            return (1.0,)
        return tuple(float(value) for value in self._slide.level_downsamples)

    def configure_magnification(
        self,
        target_magnification: float,
        source_magnification: Optional[float] = None,
    ) -> MagnificationPlan:
        """Choose the pyramid level and resize that give one magnification.

        Args:
            target_magnification (float):
                Magnification later reads return, for example 20 for 20x.
            source_magnification (float, optional):
                Level-0 magnification to use instead of the slide metadata. By
                default it is looked up with `slide_magnification`.

        Returns:
            MagnificationPlan:
                The plan, also stored as ``self.plan``.

        Raises:
            ValueError:
                If the level-0 magnification is unknown, or lower than the
                target.

        """
        base, _source = slide_magnification(self.path, self.properties, source_magnification)
        self.plan = build_magnification_plan(
            base,
            target_magnification,
            self.level_downsamples,
        )

        return self.plan

    @property
    def target_dimensions(self) -> Tuple[int, int]:
        """Image ``(width, height)`` in pixels at the configured magnification."""
        if self.plan is None:
            raise RuntimeError("configure_magnification() must be called first")
        return self.plan.target_dimensions(self.dimensions)

    def read_at_magnification(self, location: Tuple[int, int], size: Tuple[int, int]) -> PILImage:
        """Read a window given in pixels of the target magnification.

        Args:
            location (Tuple[int, int]):
                Top-left ``(x, y)`` on the target grid.
            size (Tuple[int, int]):
                Output ``(width, height)`` on the target grid.

        Returns:
            PIL.Image.Image:
                Opaque RGBA image of exactly ``size``. Parts outside the slide
                and parts the scanner skipped are white.

        Raises:
            RuntimeError:
                If `configure_magnification` was not called first.

        """
        from PIL import Image

        if self.plan is None:
            raise RuntimeError("configure_magnification() must be called first")
        location0 = self.plan.target_to_level0(location)
        if self._slide is not None:
            image = _on_white(
                self._slide.read_region(
                    location0, self.plan.level, self.plan.native_read_size(size)
                )
            )
        else:
            x0, y0 = location0
            scale = self.plan.level0_per_target_pixel
            source_size = (
                max(1, int(round(size[0] * scale))),
                max(1, int(round(size[1] * scale))),
            )
            image = self._read_pil_region(location0, source_size)
        if image.size != size:
            image = image.resize(size, Image.Resampling.LANCZOS)
        return image

    def _read_pil_region(self, location: Tuple[int, int], size: Tuple[int, int]) -> PILImage:
        """Crop a PIL image with white padding outside image bounds."""
        from PIL import Image

        x, y = location
        w, h = size
        iw, ih = self._pil.size
        x1, y1 = max(0, x), max(0, y)
        x2, y2 = min(iw, x + w), min(ih, y + h)
        if x2 <= x1 or y2 <= y1:
            return Image.new("RGBA", size, (255, 255, 255, 255))
        region = self._pil.crop((x1, y1, x2, y2))
        if region.size == size:
            return region
        padded = Image.new("RGBA", size, (255, 255, 255, 255))
        padded.paste(region, (x1 - x, y1 - y))
        return padded

    def close(self) -> None:
        """Release the active backend handle."""
        if self._slide is not None:
            self._slide.close()
        if self._pil is not None:
            self._pil.close()

    def __enter__(self) -> "SlideReader":
        """Return this open reader for context-manager use."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close the reader when leaving a context-manager block."""
        self.close()


def open_slide(
    path: str | Path,
    *,
    target_magnification: Optional[float] = None,
    source_magnification: Optional[float] = None,
) -> SlideReader:
    """Open a whole-slide image (or ordinary image) for inspection and reading.

    OpenSlide is used for scanner formats when installed; other images
    fall back to Pillow. Use the result as a context manager so the file is
    closed afterwards.

    Args:
        path (str or pathlib.Path):
            Slide or image file.
        target_magnification (float, optional):
            When given, `SlideReader.configure_magnification` is called so
            `SlideReader.read_at_magnification` reads at this objective.
        source_magnification (float, optional):
            Objective the slide was scanned at, for files that do not say
            (plain TIFFs). Wins over the slide metadata. Only used with
            ``target_magnification``.

    Returns:
        SlideReader:
            An open reader exposing ``dimensions``, ``properties``,
            ``level_downsamples`` and magnification-aware reads.

    Raises:
        rocqipath.utils.exceptions.SlideNotFoundError:
            If ``path`` does not exist.

    Examples:
        >>> import rocqipath as rp
        >>> with rp.open_slide("slide.svs", target_magnification=20) as slide:  # doctest: +SKIP
        ...     tile = slide.read_at_magnification((0, 0), (512, 512))

    """
    from rocqipath.utils.exceptions import SlideNotFoundError

    if not Path(path).exists():
        raise SlideNotFoundError(f"Slide not found: {path}")
    reader = SlideReader(str(path))
    if target_magnification is not None:
        reader.configure_magnification(target_magnification, source_magnification)
    return reader
