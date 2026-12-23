"""Read and write ordinary images and extracted regions.

Two kinds of images pass through here. Patches are small NumPy arrays in RGB
order, read and written with OpenCV (which itself uses BGR, so the channels are
swapped on the way). Regions and cores can be larger than memory; they are
libvips images that are saved as TIFF (`save_tif`) with a small JPEG beside
them (`save_preview`).

OpenCV, Pillow and libvips are imported inside the functions, so importing this module
works without them.

"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


@contextmanager
def large_images() -> Iterator[None]:
    """Lift Pillow's image size limit while the user's own slides are read.

    Pillow refuses images above about 179 million pixels as a guard against
    hostile files; whole slides are often larger.

    """
    from PIL import Image

    limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None
    try:
        yield
    finally:
        Image.MAX_IMAGE_PIXELS = limit


def imread_rgb(path: Path) -> Any | None:
    """Read an image with OpenCV and return an RGB array, or ``None``.

    Args:
        path (Path):
            Image file to read.

    Returns:
        Any | None:
            RGB array, or ``None`` when OpenCV cannot read the file.

    """
    import cv2 as cv

    bgr = cv.imread(str(path))
    if bgr is None:
        return None
    return cv.cvtColor(bgr, cv.COLOR_BGR2RGB)


def imwrite_rgb(path: Path, rgb: Any) -> None:
    """Write an RGB array with OpenCV, creating its parent directory.

    Args:
        path (Path):
            Destination; the extension decides the format.
        rgb (Any):
            RGB ``uint8`` array.

    Raises:
        OSError:
            If the file cannot be written, instead of OpenCV's silent failure.

    """
    import cv2 as cv

    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv.imwrite(str(path), cv.cvtColor(rgb, cv.COLOR_RGB2BGR)):
        raise OSError(f"Could not write image: {path}")


def save_tif(region: Any, tif_path: Path, cfg: Any) -> None:
    """Write a pyvips region with the extraction config's TIFF settings.

    The resolution stored in ``region`` is written with it. Files that could
    pass 4 GB are written as BigTIFF.

    Args:
        region (Any):
            pyvips image to write.
        tif_path (Path):
            Destination TIFF.
        cfg (Any):
            Config providing ``tif_tile``, ``tif_pyramid``, ``tif_compression`` and
            ``tif_quality``.

    """
    from rocqipath.io.vips import tiff_size_options

    region.tiffsave(
        str(tif_path),
        tile=cfg.tif_tile,
        pyramid=cfg.tif_pyramid,
        compression=cfg.tif_compression,
        Q=cfg.tif_quality,
        **tiff_size_options(region),
    )


def save_preview(region: Any, preview_path: Path, preview_scale: float) -> None:
    """Write a fixed-quality downscaled JPEG preview of a pyvips region.

    Args:
        region (Any):
            pyvips image to preview.
        preview_path (Path):
            Destination JPEG (quality 85, metadata stripped).
        preview_scale (float):
            Resize factor applied before saving.

    """
    region.resize(preview_scale).jpegsave(str(preview_path), Q=85, strip=True)


__all__ = ["imread_rgb", "imwrite_rgb", "large_images", "save_preview", "save_tif"]
