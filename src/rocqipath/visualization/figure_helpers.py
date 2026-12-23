"""Draw side-by-side figures and decide which existing files are current.

Comparison and overlay runs can take long, so a figure that already exists is
kept. To make sure it is the *right* figure, every PNG is saved with a key in
its metadata (field ``Keywords``): a hash of the input files (path, size and
modification time) and of the settings that affect the drawing. A file whose
key differs, or that has none, is drawn again.

Other formats (JPEG, PDF, ...) carry no readable key and are always redrawn.

"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple, Union

import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
from PIL import Image, ImageOps

from rocqipath._internal.logging import logger

#: Width and height of one panel, in inches.
PANEL_INCHES = 6.5

Box = Tuple[int, int, int, int]


def figure_key(files: Sequence[Union[str, Path]], *settings: Any) -> str:
    """Return a hash that identifies the content of a figure.

    Args:
        files (sequence of path):
            Images the figure is drawn from.
        *settings:
            Every value that changes the drawing. They need a stable ``repr``.

    Returns:
        str:
            Hexadecimal key; it changes when a file or a setting changes.

    """
    stats = [(str(Path(f).resolve()), os.stat(f).st_size, os.stat(f).st_mtime_ns) for f in files]
    return "rocqipath:" + hashlib.sha256(repr((stats, settings)).encode()).hexdigest()


def is_current(path: Path, key: str) -> bool:
    """Tell whether ``path`` is a finished PNG figure with this key.

    Args:
        path (Path):
            Figure file; it may be missing.
        key (str):
            Result of `figure_key`.

    Returns:
        bool:
            ``False`` when the file is missing, damaged, not a PNG, or was drawn from
            other files or settings.

    """
    if path.suffix.lower() != ".png" or not path.is_file():
        return False
    try:
        with Image.open(path) as image:
            return image.info.get("Keywords") == key
    except OSError:  # damaged file
        return False


def save_figure(fig: Any, path: Path, dpi: int, key: str, **options: Any) -> None:
    """Save a matplotlib figure with its key and close it.

    The file is written under a temporary name and then renamed, so an
    interrupted run leaves no half-written figure behind.

    Args:
        fig (matplotlib.figure.Figure):
            Figure to save.
        path (Path):
            Destination; the suffix sets the format. Parent folders are created.
        dpi (int):
            Resolution in dots per inch.
        key (str):
            Result of `figure_key`.
        **options:
            Further ``savefig`` options.

    """
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".partial_{path.name}")
    if path.suffix.lower() == ".png":
        options["metadata"] = {"Keywords": key}
    fig.savefig(partial, dpi=dpi, bbox_inches="tight", **options)
    plt.close(fig)
    os.replace(partial, path)
    logger.info(f"Saved figure: {path}")


def save_panels(
    images: List[Image.Image],
    path: Path,
    dpi: int,
    titles: List[str],
    key: str,
    boxes: Union[Dict[str, List[Box]], None] = None,
) -> None:
    """Save images next to each other, optionally with boxes drawn on each.

    Images much larger than their panel are reduced first; the figure looks the
    same and whole slides fit in memory.

    Args:
        images (list of PIL.Image.Image):
            One RGB image per panel, all of the same size.
        path (Path):
            Destination figure.
        dpi (int):
            Resolution in dots per inch. A panel is `PANEL_INCHES` wide.
        titles (list of str):
            One title per panel.
        key (str):
            Result of `figure_key`.
        boxes (dict of str to list of tuple, optional):
            ``(left, top, right, bottom)`` boxes in image pixels, by zoom label.
            Each label gets its own color and a legend entry.

    """
    fig, axes = plt.subplots(
        1, len(images), figsize=(PANEL_INCHES * len(images), PANEL_INCHES), dpi=dpi, squeeze=False
    )
    colors = plt.get_cmap("tab10").colors
    limit = int(2 * PANEL_INCHES * dpi)
    for ax, image, title in zip(axes[0], images, titles):
        width, height = image.size
        if max(image.size) > limit:
            image = ImageOps.contain(image, (limit, limit))
        ax.imshow(image, extent=(0, width, height, 0))
        ax.set_title(title, fontsize=12, pad=10, fontweight="bold", fontfamily="sans-serif")
        ax.axis("off")
        for index, zoom_boxes in enumerate((boxes or {}).values()):
            for left, top, right, bottom in zoom_boxes:
                for color, line in (((0.08, 0.08, 0.08), 5), (colors[index % len(colors)], 2.5)):
                    ax.add_patch(
                        mpatches.Rectangle(
                            (left, top), right - left, bottom - top, fill=False, edgecolor=color, lw=line
                        )
                    )
    if boxes:
        fig.legend(
            handles=[
                mpatches.Patch(color=colors[index % len(colors)], label=f"{zoom} ({len(found)} ROIs)")
                for index, (zoom, found) in enumerate(boxes.items())
            ],
            loc="lower center",
            ncol=min(len(boxes), 4),
            fontsize=11,
            title="Crop size",
            title_fontsize=12,
            edgecolor="black",
        )
    fig.tight_layout(rect=(0, 0.08, 1, 1) if boxes else (0, 0, 1, 1))
    save_figure(fig, path, dpi, key, facecolor="white")


__all__ = ["figure_key", "is_current", "save_figure", "save_panels"]
