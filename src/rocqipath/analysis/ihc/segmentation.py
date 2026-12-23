"""Outline cells with Cellpose and measure their DAB stain.

The building blocks of the ``"cellpose"`` detector of `rocqipath.quantify_ihc`:

1.  `segment_cells` gives every cell of a tile its own label, stained or not.
    The RGB tile is passed as it is; Cellpose 4 takes three channels in any
    order.
2.  `dab_optical_density` separates the brown DAB dye from the blue
    haematoxylin (colour deconvolution) and gives its optical density per pixel,
    in base-10 units: 0 is no stain, 1 means that a tenth of the light passes.
3.  `dab_per_cell` averages that density over each cell and a thin rim around
    it, because CD3 and CD8 stain the membrane around the nucleus.

Needs the ``cellpose`` extra. The model weights (about 1.2 GB) are downloaded by
Cellpose on first use, unless a local file is given.

References:
    Stringer C., Wang T., Michaelos M., Pachitariu M., "Cellpose: a generalist
    algorithm for cellular segmentation", Nature Methods 18, 2021.

    Pachitariu M., Rariden M., Stringer C., "Cellpose-SAM: superhuman
    generalization for cellular segmentation", bioRxiv, 2025.

    Ruifrok A.C., Johnston D.A., "Quantification of histochemical staining by
    color deconvolution", Analytical and Quantitative Cytology and Histology
    23(4), 2001.

"""

from __future__ import annotations

import logging
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np
from scipy import ndimage
from skimage.color import rgb2hed
from skimage.segmentation import expand_labels

from rocqipath._internal.logging import logger
from rocqipath.tools.tissue.semantic import _resolve_device

#: Smallest intensity range (0 to 255) that is stretched to full contrast for the model.
MIN_CONTRAST = 50


def _cellpose_imports() -> tuple[Any, Any]:
    """Import the optional model stack.

    Returns:
        tuple:
            The ``torch`` module and Cellpose's ``CellposeModel`` class.

    Raises:
        ImportError:
            If the ``cellpose`` extra is not installed, or Cellpose is older than
            version 4, whose models and channels were different.

    """
    try:
        import torch
        from cellpose.models import CellposeModel

        if int(version("cellpose").split(".")[0]) < 4:
            raise ImportError(f"Cellpose {version('cellpose')} is too old")
    except (ImportError, OSError) as exc:
        raise ImportError(
            f"The Cellpose detector requires 'rocqipath[cellpose]' ({exc}). Without it, "
            'use detector="threshold", which finds positive cells only.'
        ) from exc
    return torch, CellposeModel


@lru_cache(maxsize=1)
def _model(weights: str | None, device: str) -> Any:
    """Load the model once and reuse it for every slide.

    Args:
        weights (str or None):
            Local weights file; ``None`` uses the published ones, downloaded on
            first use.
        device (str):
            ``"auto"``, ``"cpu"`` or ``"cuda"``.

    Returns:
        CellposeModel:
            The model, kept for the last settings used.

    Raises:
        FileNotFoundError:
            If ``weights`` does not exist. Cellpose itself would use its default
            model instead.
        ImportError:
            If the ``cellpose`` extra is not installed.
        RuntimeError:
            If ``"cuda"`` is requested but torch sees no GPU.

    """
    if weights is not None and not Path(weights).is_file():
        raise FileNotFoundError(f"Cellpose weights not found: {weights}")
    torch, model_type = _cellpose_imports()
    logging.getLogger("cellpose").setLevel(logging.WARNING)  # it logs its settings for every tile
    resolved = _resolve_device(device)
    logger.info(f"Loading Cellpose {version('cellpose')} on {resolved}")
    return model_type(
        gpu=resolved == "cuda",
        device=torch.device(resolved),
        **({} if weights is None else {"pretrained_model": str(weights)}),
    )


def segment_cells(model: Any, rgb: np.ndarray, *, min_size: int, batch_size: int) -> np.ndarray:
    """Outline every cell of one tile.

    Cellpose stretches each colour channel between its 1st and 99th percentile.
    In a nearly empty tile those percentiles are only noise, which would be blown
    up to full contrast, so here the range is never narrower than
    `MIN_CONTRAST`. Tiles with visible nuclei have a wider range and are
    stretched exactly as Cellpose does by default.

    Args:
        model (CellposeModel):
            Loaded model.
        rgb (numpy.ndarray):
            ``(H, W, 3)`` ``uint8`` RGB tile.
        min_size (int):
            Smaller outlines, in pixels, are dropped.
        batch_size (int):
            Number of 256 px windows given to the network at once.

    Returns:
        numpy.ndarray:
            ``(H, W)`` integer image: 0 is background, 1, 2, ... are the cells.

    """
    low, high = np.percentile(rgb, (1, 99), axis=(0, 1))
    low = np.minimum(low, high - MIN_CONTRAST)
    masks = model.eval(
        rgb,
        channel_axis=-1,
        normalize={"lowhigh": np.stack([low, high], axis=1).tolist()},
        min_size=min_size,
        batch_size=batch_size,
    )[0]
    return np.asarray(masks).reshape(rgb.shape[:2]).astype(np.int32)


def dab_optical_density(rgb: np.ndarray) -> np.ndarray:
    """Return the optical density of the DAB dye in every pixel.

    Args:
        rgb (numpy.ndarray):
            ``(H, W, 3)`` ``uint8`` RGB image.

    Returns:
        numpy.ndarray:
            ``(H, W)`` array in base-10 optical density units, never negative.

    Examples:
        >>> import numpy as np
        >>> brown_and_blue = np.array([[[110, 60, 25], [85, 95, 160]]], np.uint8)
        >>> dab_optical_density(brown_and_blue).round(2).tolist()
        [[1.3, 0.0]]

    """
    # rgb2hed divides the logarithm by log(1e-6), which is -6 in base 10
    return rgb2hed(rgb)[..., 2] * 6


def dab_per_cell(rgb: np.ndarray, labels: np.ndarray, expansion_px: float) -> np.ndarray:
    """Average the DAB optical density over every cell and its rim.

    Rims of neighbours do not overlap: a pixel belongs to the nearest cell.

    Args:
        rgb (numpy.ndarray):
            ``(H, W, 3)`` ``uint8`` RGB tile.
        labels (numpy.ndarray):
            ``(H, W)`` cell labels, 0 for background.
        expansion_px (float):
            Width of the rim in pixels; 0 measures the outline alone.

    Returns:
        numpy.ndarray:
            Mean density at the index of each label. Index 0 and unused labels
            are 0.

    """
    grown = expand_labels(labels, expansion_px)
    count = np.bincount(grown.ravel())
    total = ndimage.sum_labels(dab_optical_density(rgb), grown, np.arange(count.size))
    mean = total / np.maximum(count, 1)
    mean[0] = 0
    return mean


__all__ = ["MIN_CONTRAST", "dab_optical_density", "dab_per_cell", "segment_cells"]
