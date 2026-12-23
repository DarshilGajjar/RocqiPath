"""libvips helpers for regions too large to hold in memory.

libvips builds a lazy graph: cropping, resizing and masking cost nothing until
the result is saved, and saving streams through the image tile by tile. The
extraction workflows use these helpers to cut regions of any size:

1. `open_vips_pyramid_level` opens one level of the slide pyramid;
2. `flatten_white` turns unscanned (transparent) areas white;
3. `resample_region` brings a level-0 crop to the wanted magnification and
   records the pixel size;
4. `apply_component_mask` whitens everything outside one piece of tissue;
5. `tiff_size_options` picks BigTIFF for files over 4 GB.

Pixel sizes are in micrometres; libvips resolutions are in pixels per
millimetre. NumPy and pyvips are imported inside the functions, so importing
this module works without them.

"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


def flatten_white(image: Any) -> Any:
    """Replace transparency by white, the colour of empty glass.

    Scanners mark areas they did not scan as transparent black. Without this
    step those areas become solid black, which looks like dense tissue.

    Args:
        image (Any):
            pyvips image.

    Returns:
        Any:
            The image without its alpha band; unchanged when it has none.

    """
    return image.flatten(background=255) if image.hasalpha() else image


def tiff_size_options(image: Any) -> dict[str, bool]:
    """Return the save option that lets a large TIFF exceed 4 GB.

    Classic TIFF stops at 4 GB and libvips then fails after writing for
    minutes. BigTIFF has no such limit but is read by fewer programs, so it is
    only chosen when the uncompressed pyramid would not fit.

    Args:
        image (Any):
            8-bit pyvips image about to be saved.

    Returns:
        dict[str, bool]:
            ``{"bigtiff": True}`` or ``{"bigtiff": False}`` for ``tiffsave``.

    """
    return {"bigtiff": image.width * image.height * image.bands * 4 / 3 > 4e9}


def vips_to_numpy_rgb(image: Any) -> Any:
    """Convert a pyvips image into an RGB uint8 array.

    Args:
        image (Any):
            pyvips image. Transparent pixels become white; bands after the
            third are dropped.

    Returns:
        Any:
            ``uint8`` array of shape ``(height, width, 3)``.

    """
    import numpy as np

    image = flatten_white(image)
    if image.bands > 3:
        image = image[:3]
    return np.ndarray(
        buffer=image.write_to_memory(),
        dtype=np.uint8,
        shape=[image.height, image.width, image.bands],
    )[:, :, :3]


def vips_properties(image: Any) -> dict[str, Any]:
    """Return readable libvips metadata without failing on lazy fields.

    Args:
        image (Any):
            pyvips image.

    Returns:
        dict[str, Any]:
            Field name mapped to value; fields that fail to read are skipped.

    """
    properties: dict[str, Any] = {}
    for key in image.get_fields():
        try:
            properties[key] = image.get(key)
        except Exception:
            continue
    return properties


def open_vips_pyramid_level(path: Path, level: int) -> Any:
    """Open a pyramid level using the first syntax supported by the slide.

    Args:
        path (Path):
            Slide file.
        level (int):
            Pyramid level; ``[level=]`` then ``[page=]`` syntax is tried.

    Returns:
        Any:
            The level opened for sequential access. Level 0 falls back to opening
            the plain file.

    Raises:
        pyvips.Error:
            If the level does not exist or the file cannot be read.
        OSError:
            If level 0 cannot be read and libvips lacks OpenSlide support.

    """
    import pyvips

    last_error: Exception | None = None
    for parameter in (f"[level={level}]", f"[page={level}]"):
        try:
            return pyvips.Image.new_from_file(
                f"{path}{parameter}",
                access=pyvips.enums.Access.SEQUENTIAL,
            )
        except pyvips.Error as exc:
            last_error = exc
    if level == 0:
        try:
            return pyvips.Image.new_from_file(str(path), access="sequential")
        except pyvips.Error as exc:
            try:
                pyvips.Image.openslideload  # noqa: B018
            except AttributeError:
                raise OSError(
                    f"libvips cannot read {path.name}. This libvips was built without OpenSlide "
                    "support (the pyvips-binary wheel is), which NDPI, SCN, MRXS and VMS slides "
                    "need. Install libvips from your system (apt install libvips, brew install "
                    "vips) and uninstall pyvips-binary, or convert the slide to a tiled TIFF"
                ) from exc
            raise
    raise last_error or RuntimeError(f"Pyramid level {level} is unavailable")


def resample_region(
    region: Any,
    *,
    source_magnification: float,
    target_magnification: float,
    mpp_x: float,
    mpp_y: float,
) -> Any:
    """Resize a level-0 region to an exact magnification and record its pixel size.

    The saved TIFF then carries the true micrometres per pixel, so programs
    that open it (OpenSlide, QuPath, `rocqipath.quantify_ihc`) measure correct
    areas. Without the tag libvips writes 1 pixel per millimetre.

    The scanner's image description (Aperio, OME-XML) is dropped. libvips would
    copy it into the saved file, where it states the magnification and pixel
    size of the whole slide and readers trust it more than the resolution tag.

    Args:
        region (Any):
            Level-0 pyvips image.
        source_magnification (float):
            Magnification of ``region``.
        target_magnification (float):
            Wanted magnification; may not exceed the source.
        mpp_x (float):
            Horizontal pixel size of ``region`` in micrometres.
        mpp_y (float):
            Vertical pixel size of ``region`` in micrometres.

    Returns:
        Any:
            The resized image with ``xres`` and ``yres`` set in pixels per mm
            and without an image description.

    Raises:
        ValueError:
            If the target magnification exceeds the source magnification.

    """
    if target_magnification > source_magnification:
        raise ValueError(
            f"target_magnification ({target_magnification:g}x) exceeds "
            f"source_magnification ({source_magnification:g}x)"
        )
    scale = target_magnification / source_magnification
    if not math.isclose(scale, 1.0, rel_tol=1e-6):
        region = region.resize(scale)
    region = region.copy(xres=1000.0 * scale / mpp_x, yres=1000.0 * scale / mpp_y)
    if "image-description" in region.get_fields():
        region.remove("image-description")
    return region


def apply_component_mask(region: Any, component_mask: Any) -> Any:
    """Keep one semantic component and paint everything else white.

    ``component_mask`` is the exact component inside its bounding box. It is
    resized with nearest-neighbour sampling so it stays binary and never blends
    pixels across the boundary; pixels inside the mask pass through unchanged.

    Args:
        region (Any):
            pyvips image of the component's bounding box.
        component_mask (Any):
            2-D non-empty binary array of the component in that box; any size.

    Returns:
        Any:
            The region with every pixel outside the component set to white.

    Raises:
        ValueError:
            If the mask is not two-dimensional or holds no component pixels.

    """
    import numpy as np
    import pyvips

    mask = np.ascontiguousarray(component_mask.astype(np.uint8))
    if mask.ndim != 2 or mask.size == 0:
        raise ValueError(f"Invalid component mask shape: {mask.shape}")
    if not np.any(mask):
        raise ValueError("Component mask is empty")

    # Do NOT add .copy_memory(): new_from_memory only wraps the buffer and pyvips
    # carries that reference through resize/crop/ifthenelse. copy_memory drops it,
    # so the buffer can be freed while the lazy tiffsave graph still reads it
    # (segfault with no Python traceback).
    mask_vips = pyvips.Image.new_from_memory(
        mask.tobytes(), mask.shape[1], mask.shape[0], 1, "uchar"
    )
    mask_vips = mask_vips.resize(
        region.width / mask_vips.width,
        vscale=region.height / mask_vips.height,
        kernel="nearest",
    )
    # resize can be off by one pixel from float rounding: crop excess, pad missing.
    mask_vips = mask_vips.crop(
        0, 0, min(mask_vips.width, region.width), min(mask_vips.height, region.height)
    )
    if mask_vips.width != region.width or mask_vips.height != region.height:
        mask_vips = mask_vips.embed(0, 0, region.width, region.height, extend="black")
    return mask_vips.ifthenelse(region, [255] * region.bands)


def rgb_ome_xml(
    width: int,
    height: int,
    name: str,
    mpp_x: float | None,
    mpp_y: float | None,
) -> str:
    """Build minimal valid OME-XML for one interleaved RGB image.

    Args:
        width (int):
            Image width in pixels.
        height (int):
            Image height in pixels.
        name (str):
            Image name stored in the XML.
        mpp_x (float | None):
            Microns per pixel along x; left out when missing or not positive.
        mpp_y (float | None):
            Microns per pixel along y; left out when missing or not positive.

    Returns:
        str:
            OME-XML document with an XML declaration.

    """
    namespace = "http://www.openmicroscopy.org/Schemas/OME/2016-06"
    ET.register_namespace("", namespace)
    ome = ET.Element(f"{{{namespace}}}OME")
    image = ET.SubElement(ome, f"{{{namespace}}}Image", ID="Image:0", Name=name)
    attributes = {
        "ID": "Pixels:0",
        "DimensionOrder": "XYCZT",
        "Type": "uint8",
        "SizeX": str(width),
        "SizeY": str(height),
        "SizeC": "3",
        "SizeZ": "1",
        "SizeT": "1",
        "Interleaved": "true",
    }
    if mpp_x and mpp_x > 0:
        attributes.update(PhysicalSizeX=str(mpp_x), PhysicalSizeXUnit="µm")
    if mpp_y and mpp_y > 0:
        attributes.update(PhysicalSizeY=str(mpp_y), PhysicalSizeYUnit="µm")
    pixels = ET.SubElement(image, f"{{{namespace}}}Pixels", attributes)
    ET.SubElement(
        pixels,
        f"{{{namespace}}}Channel",
        ID="Channel:0:0",
        Name="RGB",
        SamplesPerPixel="3",
    )
    ET.SubElement(pixels, f"{{{namespace}}}TiffData")
    return ET.tostring(ome, encoding="unicode", xml_declaration=True)


__all__ = [
    "apply_component_mask",
    "flatten_white",
    "open_vips_pyramid_level",
    "resample_region",
    "rgb_ome_xml",
    "tiff_size_options",
    "vips_properties",
    "vips_to_numpy_rgb",
]
