"""libvips helpers with intentionally function-local heavy imports.

NumPy and pyvips stay inside the functions so importing ``rocqipath.io``
never pulls an optional imaging backend into a lightweight installation.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


def vips_to_numpy_rgb(image: Any) -> Any:
    """Convert a pyvips image into an owned three-channel RGB uint8 array."""
    import numpy as np

    if image.hasalpha():
        image = image.flatten()
    if image.bands > 3:
        image = image[:3]
    return np.ndarray(
        buffer=image.write_to_memory(),
        dtype=np.uint8,
        shape=[image.height, image.width, image.bands],
    )[:, :, :3]


def vips_properties(image: Any) -> dict[str, Any]:
    """Return readable libvips metadata without failing on lazy fields."""
    properties: dict[str, Any] = {}
    for key in image.get_fields():
        try:
            properties[key] = image.get(key)
        except Exception:
            continue
    return properties


def open_vips_pyramid_level(path: Path, level: int) -> Any:
    """Open a pyramid level using the first syntax supported by the slide."""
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
        return pyvips.Image.new_from_file(str(path), access="sequential")
    raise last_error or RuntimeError(f"Pyramid level {level} is unavailable")


def resample_region(
    region: Any,
    *,
    source_magnification: float,
    target_magnification: float,
) -> Any:
    """Resample a level-0 region to an exact physical magnification.

    The result is tagged with the matching resolution (10 um/px == 1x, so
    xres = 100 * magnification px/mm). Without this the TIFF keeps whatever the
    source loader reported, often an uncalibrated default that OpenSlide later
    reads as e.g. 2540 um/px, and alignment then derives a 0.004x slide.
    """
    if target_magnification > source_magnification:
        raise ValueError(
            f"target_magnification ({target_magnification:g}x) exceeds "
            f"source_magnification ({source_magnification:g}x)"
        )
    scale = target_magnification / source_magnification
    if not math.isclose(scale, 1.0, rel_tol=1e-6):
        region = region.resize(scale)
    pixels_per_mm = 100.0 * target_magnification
    return region.copy(xres=pixels_per_mm, yres=pixels_per_mm)


def apply_component_mask(region: Any, component_mask: Any) -> Any:
    """Keep one semantic component and paint everything else white.

    ``component_mask`` is the exact component inside its bounding box. It is
    resized with nearest-neighbour sampling so it stays binary and never blends
    pixels across the boundary; pixels inside the mask pass through unchanged.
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
    """Build minimal valid OME-XML for one interleaved RGB image."""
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
    "open_vips_pyramid_level",
    "resample_region",
    "rgb_ome_xml",
    "vips_properties",
    "vips_to_numpy_rgb",
]
