"""Draw a numbered grid of tissue cells on a picture of a slide."""

from __future__ import annotations

from typing import Container, Optional

import matplotlib.patches as patches
import matplotlib.pyplot as plt
from PIL import Image

from rocqipath._internal.logging import logger


def plot_selector_map(
    thumb_img: Image.Image,
    valid_ids: Container[int],
    rows: int,
    cols: int,
    output_path: Optional[str] = None,
    *,
    show: bool = True,
) -> None:
    """Draw a numbered grid on a thumbnail and highlight the tissue cells.

    Args:
        thumb_img (PIL.Image.Image):
            Slide thumbnail.
        valid_ids (container of int):
            Cells to highlight, numbered from 0 row by row.
        rows (int):
            Number of grid rows.
        cols (int):
            Number of grid columns.
        output_path (str, optional):
            Image file to write; nothing is saved when omitted.
        show (bool):
            Also show the figure for one second. Default ``True``; use ``False``
            in scripts.

    Examples:
        >>> from PIL import Image
        >>> plot_selector_map(Image.new("RGB", (100, 100)), {0}, 2, 2, show=False)

    """
    fig, ax = plt.subplots(figsize=(10, 10), dpi=150)
    ax.imshow(thumb_img)
    ax.set_title("Grid Map - Green boxes have tissue content")

    t_w, t_h = thumb_img.size
    sx = t_w / cols
    sy = t_h / rows

    count = 0
    for r in range(rows):
        for c in range(cols):
            if count in valid_ids:
                tx, ty = c * sx, r * sy
                rect = patches.Rectangle(
                    (tx, ty), sx, sy, lw=1, edgecolor="#00FF00", facecolor="green", alpha=0.2
                )
                ax.add_patch(rect)
                ax.text(tx + 5, ty + 20, f"#{count}", color="red", fontsize=8, weight="bold")
            count += 1

    ax.axis("off")
    if output_path:
        fig.savefig(output_path)
        logger.info("Grid map saved to %s", output_path)

    if show:
        plt.show(block=False)
        plt.pause(1)
    plt.close(fig)


__all__ = ["plot_selector_map"]
