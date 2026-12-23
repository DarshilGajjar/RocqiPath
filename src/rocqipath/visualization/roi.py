"""Choose random tissue crops for comparison figures.

Positions are drawn uniformly from the inside of the H&E image, and the first
one that looks like tissue is taken: the crop, shrunk to a small thumbnail, must
be dark enough and colored enough on average. The draw depends only on the
image, the crop sizes and the seed, so the same settings give the same crops.

All boxes are ``(left, top, right, bottom)`` in pixels of the full image.

"""

from __future__ import annotations

import random
from typing import Dict, List, Tuple

import numpy as np
from PIL import Image

from rocqipath._internal.geometry import EDGE_MARGIN, REGION_THUMB_SIZE, region_bbox
from rocqipath._internal.logging import logger
from rocqipath.tools.tissue.masks import brightness_saturation_is_tissue

_MAX_ATTEMPTS = 200


def _score_crop(image: Image.Image, bbox: Tuple[int, int, int, int]) -> Tuple[float, float]:
    """Return the mean brightness and mean saturation of a crop.

    Args:
        image (PIL.Image.Image):
            Full image.
        bbox (tuple of int):
            Crop box in image pixels.

    Returns:
        Tuple[float, float]:
            ``(brightness, saturation)``, each 0 to 1, measured on a small
            thumbnail of the crop.

    """
    thumb = image.crop(bbox).resize((REGION_THUMB_SIZE,) * 2, Image.Resampling.BILINEAR)
    brightness = np.asarray(thumb.convert("L")).mean() / 255.0
    saturation = np.asarray(thumb.convert("HSV"))[..., 1].mean() / 255.0
    return float(brightness), float(saturation)


def random_tissue_box(image: Image.Image, size: int, rng: random.Random) -> Tuple[int, int, int, int]:
    """Draw one square crop box that lies on tissue.

    Args:
        image (PIL.Image.Image):
            H&E image.
        size (int):
            Edge of the crop in pixels.
        rng (random.Random):
            Source of the random positions.

    Returns:
        tuple of int:
            The crop box. If 200 positions give no tissue, the darkest of them
            is returned and a warning is logged. An image too small to hold the
            crop with a margin gives the center crop, cut to the image.

    """
    width, height = image.size
    margin_x = max(int(width * EDGE_MARGIN), size // 2)
    margin_y = max(int(height * EDGE_MARGIN), size // 2)
    x_max = width - margin_x - size
    y_max = height - margin_y - size
    if x_max <= margin_x or y_max <= margin_y:
        return region_bbox(width, height, size, "center")

    tried = []
    for _attempt in range(_MAX_ATTEMPTS):
        left = rng.randint(margin_x, x_max)
        top = rng.randint(margin_y, y_max)
        bbox = (left, top, left + size, top + size)
        brightness, saturation = _score_crop(image, bbox)
        if brightness_saturation_is_tissue(brightness, saturation):
            return bbox
        tried.append((brightness, bbox))
    logger.warning(
        f"No tissue found for a random {size} px crop in {_MAX_ATTEMPTS} attempts; "
        "the darkest position tried is used."
    )
    return min(tried)[1]


def sample_rois(
    image: Image.Image, zoom_sizes: List[Tuple[str, int]], count: int, seed: int
) -> Dict[str, List[Tuple[int, int, int, int]]]:
    """Draw ``count`` tissue crops for every zoom.

    Args:
        image (PIL.Image.Image):
            H&E image.
        zoom_sizes (list of tuple of (str, int)):
            Zoom label and crop edge in pixels.
        count (int):
            Crops per zoom.
        seed (int):
            Random seed.

    Returns:
        Dict[str, list]:
            Zoom label mapped to its crop boxes.

    """
    rng = random.Random(seed)
    return {
        label: [random_tissue_box(image, size, rng) for _ in range(count)] for label, size in zoom_sizes
    }


__all__ = ["random_tissue_box", "sample_rois"]
