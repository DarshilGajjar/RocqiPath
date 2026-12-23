"""Find pieces of tissue on a small copy of a slide.

Tissue is darker than empty glass, so an Otsu threshold on a blurred grey
thumbnail separates the two without any model:

1. `_load_thumbnail` reads the pyramid level closest to the detection
   magnification and resizes it exactly;
2. `_detect_regions` blurs it, thresholds it, and turns the outline of every
   dark area that is large (and, for cores, round) enough into a box.

Boxes are returned as fractions of the slide width and height, in reading
order (rows from top to bottom, each from left to right), so they can be
applied at any magnification.

References:
    Otsu, N. "A threshold selection method from gray-level histograms." IEEE
    Transactions on Systems, Man, and Cybernetics 9.1 (1979): 62-66.

"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, List

import cv2
import numpy as np

from rocqipath._internal.geometry import sort_contours_spatially
from rocqipath._internal.logging import logger
from rocqipath.io.vips import open_vips_pyramid_level, vips_to_numpy_rgb


def _load_thumbnail(
    wsi_path: Path, target_magnification: float, source_magnification: float
) -> np.ndarray:
    """Load a whole slide at a low magnification.

    The pyramid level closest to the target is read and resized. Images in the
    file that are not smaller copies of the slide, such as the label and the
    overview photo, are recognised by their different shape and ignored.

    Args:
        wsi_path (Path):
            Slide file.
        target_magnification (float):
            Magnification of the thumbnail.
        source_magnification (float):
            Level-0 magnification of the slide.

    Returns:
        np.ndarray:
            ``uint8`` RGB array of shape ``(height, width, 3)``; unscanned
            areas are white.

    Raises:
        ValueError:
            If the target exceeds the slide's own magnification.

    """
    base = open_vips_pyramid_level(wsi_path, 0)
    if target_magnification > source_magnification:
        raise ValueError(
            f"Detection magnification {target_magnification:g}x exceeds "
            f"{wsi_path.name}'s base magnification {source_magnification:g}x"
        )

    levels = [base]
    for number in range(1, 12):
        try:
            level = open_vips_pyramid_level(wsi_path, number)
        except Exception:  # past the last level
            break
        shrink = base.width / level.width
        # Scanners round or crop their levels a little; labels and photos differ far more.
        tolerance = 2 + base.height / base.width + 0.02 * level.height
        if shrink > 1 and abs(base.height / shrink - level.height) <= tolerance:
            levels.append(level)

    wanted = target_magnification / source_magnification
    level = min(levels, key=lambda image: abs(math.log(image.width / base.width / wanted)))
    resize = wanted * base.width / level.width
    if not math.isclose(resize, 1.0, rel_tol=1e-6):
        level = level.resize(resize)
    logger.debug(f"{wsi_path.name} | detection={target_magnification:g}x | {level.width}x{level.height}")
    return vips_to_numpy_rgb(level)


def _detect_regions(
    thumbnail: np.ndarray, min_area_fraction: float, min_circularity: float = 0.0
) -> List[Dict[str, float]]:
    """Box every dark area of a thumbnail that is large and round enough.

    Args:
        thumbnail (np.ndarray):
            RGB ``uint8`` image of shape ``(height, width, 3)``.
        min_area_fraction (float):
            Smallest accepted area as a fraction of the thumbnail. Raise it to
            drop debris, lower it to keep small biopsies.
        min_circularity (float):
            Smallest accepted ``4 * pi * area / perimeter**2``, which is 1 for
            a circle. ``0.0`` accepts any shape.

    Returns:
        List[Dict[str, float]]:
            ``rx``, ``ry``, ``rw`` and ``rh`` per area, as fractions of the
            thumbnail, in reading order.

    """
    height, width = thumbnail.shape[:2]
    blur = cv2.GaussianBlur(cv2.cvtColor(thumbnail, cv2.COLOR_RGB2GRAY), (13, 13), 0)
    _, binary = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    accepted = []
    for contour in contours:
        area = cv2.contourArea(contour)
        perimeter = cv2.arcLength(contour, True)
        if area < height * width * min_area_fraction or perimeter == 0:
            continue
        if 4 * np.pi * area / perimeter**2 >= min_circularity:
            accepted.append(contour)
    boxes = [cv2.boundingRect(contour) for contour in sort_contours_spatially(accepted)]
    return [
        {"rx": x / width, "ry": y / height, "rw": w / width, "rh": h / height}
        for x, y, w, h in boxes
    ]
