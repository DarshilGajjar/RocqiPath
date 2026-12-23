"""Decide which pixels of an image are tissue and which are glass.

Glass is bright and colourless, so tissue is found by darkness, colour or
optical density (``-log(intensity / 255)``, which grows with the amount of
stain). Several rules exist because the workflows ask different questions:

* `tissue_mask`, `tissue_fraction`, `is_tissue`: per-pixel mask of an RGB array
  by mean intensity (IHC quantification) or summed optical density (stain
  normalisation), and the share of pixels it holds;
* `pil_intensity_fraction`, `pil_is_tissue`: the same question for a Pillow
  image by grey value (patch extraction);
* `pil_brightness_saturation_fraction`, `brightness_saturation_is_tissue`: rules
  for choosing crops for figures; saturation keeps grey dirt out.

All thresholds are on the 0 to 255 scale unless stated otherwise. The results
depend on the magnification: at low magnification small gaps vanish and the
tissue area grows. NumPy, Pillow and OpenCV are imported inside the functions.

References:
    Otsu, N. "A threshold selection method from gray-level histograms." IEEE
    Transactions on Systems, Man, and Cybernetics 9.1 (1979): 62-66.

"""

from __future__ import annotations

from typing import Any


def tissue_mask(
    rgb: Any,
    *,
    method: str = "mean_intensity",
    intensity_threshold: float = 235,
    optical_density_threshold: float = 0.15,
) -> Any:
    """Return a boolean tissue mask using a named method.

    Args:
        rgb (array-like):
            Image with shape ``(height, width, channels)`` in 8-bit RGB
            intensity space. Coordinates are pixels in the supplied image,
            independent of slide pyramid level.
        method ({"mean_intensity", "optical_density_sum"}, optional):
            Detector to apply.
        intensity_threshold (float, optional):
            Pixels whose mean RGB intensity is strictly below this value are
            tissue for ``"mean_intensity"``.
        optical_density_threshold (float, optional):
            Pixels whose summed optical density is strictly above this value
            are tissue for ``"optical_density_sum"``.

    Returns:
        numpy.ndarray:
            Boolean mask with shape ``(height, width)``.

    Raises:
        ValueError:
            If ``rgb`` has fewer than three channels for mean-intensity
            detection or if ``method`` is unknown.

    Notes:
        The strict comparison directions and the ``+1``/``1e-6`` optical-density
        offsets are deliberate; changing them shifts which pixels count as tissue.

    """
    import numpy as np

    if method == "mean_intensity":
        if rgb.ndim != 3 or rgb.shape[2] < 3:
            raise ValueError("rgb must have shape (height, width, channels>=3)")
        return np.mean(rgb[..., :3], axis=2) < intensity_threshold
    if method == "optical_density_sum":
        optical_density = -np.log((rgb.astype(np.float32) + 1.0) / 255.0 + 1e-6)
        return optical_density.sum(axis=-1) > optical_density_threshold
    raise ValueError(f"Unknown tissue-mask method: {method!r}")


def tissue_fraction(
    rgb: Any,
    *,
    method: str = "mean_intensity",
    intensity_threshold: float = 235,
    optical_density_threshold: float = 0.15,
) -> float:
    """Return the fraction of pixels selected by `tissue_mask`.

    Args:
        rgb (array-like):
            RGB pixels in the coordinate space being evaluated.
        method ({"mean_intensity", "optical_density_sum"}, optional):
            Tissue detector passed unchanged to `tissue_mask`.
        intensity_threshold (float, optional):
            Mean-intensity cutoff on the 0–255 scale.
        optical_density_threshold (float, optional):
            Summed optical-density cutoff.

    Returns:
        float:
            Tissue-pixel fraction in ``[0, 1]``.

    See Also:
        is_tissue
            Apply an inclusive minimum-fraction gate.

    """
    import numpy as np

    mask = tissue_mask(
        rgb,
        method=method,
        intensity_threshold=intensity_threshold,
        optical_density_threshold=optical_density_threshold,
    )
    return float(np.mean(mask))


def is_tissue(
    rgb: Any,
    *,
    threshold: float,
    method: str = "mean_intensity",
    intensity_threshold: float = 235,
    optical_density_threshold: float = 0.15,
) -> bool:
    """Test whether a tissue fraction meets an inclusive cutoff.

    Args:
        rgb (array-like):
            RGB pixels in the coordinate space being evaluated.
        threshold (float):
            Minimum accepted tissue fraction in ``[0, 1]``.
        method ({"mean_intensity", "optical_density_sum"}, optional):
            Tissue detector passed to `tissue_fraction`.
        intensity_threshold (float, optional):
            Mean-intensity cutoff on the 0–255 scale.
        optical_density_threshold (float, optional):
            Summed optical-density cutoff.

    Returns:
        bool:
            ``True`` when the measured fraction is greater than or equal to
            ``threshold``.

    Notes:
        The fraction comparison is inclusive even though each pixel-level
        intensity or optical-density comparison is strict.

    """
    return (
        tissue_fraction(
            rgb,
            method=method,
            intensity_threshold=intensity_threshold,
            optical_density_threshold=optical_density_threshold,
        )
        >= threshold
    )


def pil_intensity_fraction(image: Any, *, intensity_threshold: int = 235) -> float:
    """Return the grayscale tissue fraction for a PIL patch.

    Args:
        image (PIL.Image.Image):
            Patch at any magnification or PIL mode; converted to grayscale.
        intensity_threshold (int, optional):
            Strict grayscale cutoff on the 0–255 scale.

    Returns:
        float:
            Fraction of grayscale pixels strictly below the cutoff.

    """
    import numpy as np

    return float(np.mean(np.array(image.convert("L")) < intensity_threshold))


def pil_is_tissue(
    image: Any,
    *,
    threshold: float,
    intensity_threshold: int = 235,
) -> bool:
    """Test a PIL patch against an inclusive tissue-fraction cutoff.

    Args:
        image (PIL.Image.Image):
            Patch at any magnification or PIL mode.
        threshold (float):
            Minimum accepted tissue fraction in ``[0, 1]``.
        intensity_threshold (int, optional):
            Strict grayscale tissue cutoff on the 0–255 scale.

    Returns:
        bool:
            Whether the patch fraction is greater than or equal to
            ``threshold``.

    """
    return pil_intensity_fraction(image, intensity_threshold=intensity_threshold) >= threshold


def pil_brightness_saturation_fraction(
    image: Any,
    bbox: tuple[int, int, int, int],
    *,
    thumbnail_size: int = 64,
    brightness_threshold: int = 220,
    saturation_threshold: float = 0.05,
) -> float:
    """Return brightness-and-saturation tissue coverage for a crop.

    Args:
        image (PIL.Image.Image):
            Source image in any PIL mode.
        bbox (tuple of int):
            ``(left, top, right, bottom)`` in source-image pixels.
        thumbnail_size (int, optional):
            Width and height in pixels of the scoring thumbnail.
        brightness_threshold (int, optional):
            Strict grayscale cutoff on the 0–255 scale.
        saturation_threshold (float, optional):
            Strict HSV saturation cutoff expressed as a fraction in ``[0, 1]``.

    Returns:
        float:
            Fraction of thumbnail pixels passing both strict gates.

    Notes:
        Resizing uses Pillow bilinear resampling. Changing the interpolation
        changes boundary pixels and therefore tissue coverage.

    """
    import numpy as np
    from PIL import Image

    crop = image.crop(bbox)
    thumbnail = crop.resize(
        (thumbnail_size, thumbnail_size),
        Image.Resampling.BILINEAR,
    )
    gray = np.asarray(thumbnail.convert("L"))
    saturation = np.asarray(thumbnail.convert("HSV"))[..., 1]
    tissue = (gray < brightness_threshold) & (saturation > saturation_threshold * 255)
    return float(tissue.mean())


def brightness_saturation_is_tissue(
    brightness: float,
    saturation: float,
    *,
    brightness_threshold: int = 220,
    saturation_threshold: float = 0.05,
) -> bool:
    """Apply the mean brightness and saturation crop gate.

    Args:
        brightness (float):
            Mean brightness normalized to ``[0, 1]``.
        saturation (float):
            Mean saturation normalized to ``[0, 1]``.
        brightness_threshold (int, optional):
            Inclusive brightness ceiling on the 0–255 scale.
        saturation_threshold (float, optional):
            Inclusive saturation floor in ``[0, 1]``.

    Returns:
        bool:
            Whether both inclusive conditions pass.

    """
    return brightness <= brightness_threshold / 255.0 and saturation >= saturation_threshold


__all__ = [
    "brightness_saturation_is_tissue",
    "is_tissue",
    "pil_brightness_saturation_fraction",
    "pil_intensity_fraction",
    "pil_is_tissue",
    "tissue_fraction",
    "tissue_mask",
]
