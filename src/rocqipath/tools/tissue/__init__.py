"""Tell tissue from glass, for extraction, IHC quantification and stain workflows.

The pixel rules of `rocqipath.tools.tissue.masks` are exported here.

Region detectors (`rocqipath.tools.tissue.detection`, `rocqipath.tools.tissue.semantic`)
need OpenCV or TIAToolbox and are imported from their modules directly.

"""

from .masks import (
    brightness_saturation_is_tissue,
    is_tissue,
    pil_brightness_saturation_fraction,
    pil_intensity_fraction,
    pil_is_tissue,
    tissue_fraction,
    tissue_mask,
)

__all__ = [
    "brightness_saturation_is_tissue",
    "is_tissue",
    "pil_brightness_saturation_fraction",
    "pil_intensity_fraction",
    "pil_is_tissue",
    "tissue_fraction",
    "tissue_mask",
]
