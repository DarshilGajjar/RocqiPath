"""Find which cells of a grid laid over the reference slide hold tissue."""

from __future__ import annotations

from typing import List, Tuple

import numpy as np
from PIL import Image

from rocqipath._internal.logging import logger


def generate_grid_map(self) -> Tuple[Image.Image, List[int]]:
    """Find the grid cells of the reference slide that hold tissue.

    A cell counts as tissue when more than 5 % of its pixels on a thumbnail
    1000 px high are darker than gray level 230.

    Returns:
        tuple:
            ``(thumbnail, valid_grids)``: the RGB thumbnail and the row-major
            indices of tissue cells. Both are also stored on the registrar as
            ``map_thumb`` and ``valid_grids``. Nothing is written to disk.

    """
    rows = cols = self.config["grid_density"]
    thumb_h = 1000
    self.map_thumb = self.slide_ref.get_thumbnail((int(thumb_h * self.w / self.h), thumb_h))
    mask = np.array(self.map_thumb.convert("L")) < 230

    step_y = mask.shape[0] / rows
    step_x = mask.shape[1] / cols
    self.valid_grids = []
    for idx in range(rows * cols):
        r, c = divmod(idx, cols)
        cell = mask[
            int(r * step_y) : int((r + 1) * step_y), int(c * step_x) : int((c + 1) * step_x)
        ]
        if cell.size and np.count_nonzero(cell) / cell.size > 0.05:
            self.valid_grids.append(idx)

    logger.info(f"[GRID] {len(self.valid_grids)} tissue grids out of {rows * cols} total.")
    return self.map_thumb, self.valid_grids
