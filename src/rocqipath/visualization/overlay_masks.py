"""Turn marker stains into masks and paint them over each other.

A mask is found in OpenCV's HSV color space (hue 0-179, saturation and value
0-255) by `_marker_mask`; `_build_composite` paints the masks in their colors.

"""

from __future__ import annotations

from typing import Dict

import cv2
import numpy as np

from rocqipath.visualization.config import MarkerProfile, OverlayCombo, OverlayConfig


def _marker_mask(img_rgb: np.ndarray, profile: MarkerProfile) -> np.ndarray:
    """Find the pixels of one patch that show a marker's stain.

    1. Keep pixels whose hue lies in ``hue_range`` and whose saturation is at
       least ``sat_min``. Fewer than 10 such pixels give an empty mask.
    2. Among them, split dark from light with an Otsu threshold on the value
       channel and keep the dark part, i.e. the stronger stain. If all are
       equally dark, all are kept.

    Because of step 2 a patch with only faint staining still gets a mask: the
    mask shows where the stain is strongest *within* the patch and is not a
    positive/negative call.

    Args:
        img_rgb (np.ndarray):
            ``(height, width, 3)`` RGB ``uint8`` patch.
        profile (MarkerProfile):
            Hue range and saturation floor of the marker.

    Returns:
        np.ndarray:
            Boolean mask of shape ``(height, width)``.

    """
    hue, saturation, value = cv2.split(cv2.cvtColor(img_rgb, cv2.COLOR_RGB2HSV))
    low, high = profile.hue_range
    gate = (hue >= low) & (hue <= high) & (saturation >= profile.sat_min)
    if gate.sum() < 10:
        return np.zeros_like(gate)
    darkness = 255 - value
    gated = darkness[gate]
    if gated.max() == gated.min():
        return gate
    threshold, _ = cv2.threshold(gated, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return gate & (darkness > threshold)


def _build_composite(
    images: Dict[str, np.ndarray],
    masks: Dict[str, np.ndarray],
    combo: OverlayCombo,
    cfg: OverlayConfig,
) -> np.ndarray:
    """Paint the overlay markers of one combination over its base.

    The base is its own mask on black (``base_render_mode="mask"``) or its
    original pixels (``"original"``). Overlays are painted in list order at full
    opacity, so a later marker hides earlier ones where they coincide.

    Args:
        images (dict of str to np.ndarray):
            RGB patches by marker key.
        masks (dict of str to np.ndarray):
            Masks from `_marker_mask` by marker key.
        combo (OverlayCombo):
            Base and overlay markers.
        cfg (OverlayConfig):
            Marker colors and ``base_render_mode``.

    Returns:
        np.ndarray:
            ``(height, width, 3)`` RGB ``uint8`` image.

    """
    if cfg.base_render_mode == "original":
        canvas = images[combo.base].copy()
    else:
        canvas = np.zeros_like(images[combo.base])
        canvas[masks[combo.base]] = cfg.markers[combo.base].color
    for marker in combo.overlays:
        canvas[masks[marker]] = cfg.markers[marker].color
    return canvas
