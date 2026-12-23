"""Look at extracted H&E/IHC patch pairs one after the other.

Meant for a notebook or a desktop session: nothing is saved.

"""

from __future__ import annotations

import random
from typing import Union

import matplotlib.image as mpimg
import matplotlib.pyplot as plt

from rocqipath._internal.logging import logger
from rocqipath.io.discovery import discover_patch_pairs


def view_pairs(grid_folder: str, num_to_show: Union[int, str] = "all") -> None:
    """Show patch pairs side by side, one figure per pair.

    Pairs are found with `rocqipath.io.discovery.discover_patch_pairs`. If a
    pair cannot be read, a warning is logged and the next one is shown.

    Args:
        grid_folder (str):
            Output folder of one case, or a folder with ``HnE`` and ``IHC``
            subfolders.
        num_to_show (int or str):
            Number of pairs, picked at random, or ``"all"`` (the default).

    Examples:
        >>> view_pairs("results/patch_extraction/case01_CD8", 5)  # doctest: +SKIP

    """
    pairs = discover_patch_pairs(grid_folder)
    if not pairs:
        logger.warning("No paired patches found under %s", grid_folder)
        return
    if num_to_show != "all":
        picked = random.sample(range(len(pairs)), min(int(num_to_show), len(pairs)))
        pairs = [pairs[index] for index in sorted(picked)]

    logger.info("Showing %s pairs from %s", len(pairs), grid_folder)
    for he_path, ihc_path, name in pairs:
        try:
            panels = [("H&E (Ref)", mpimg.imread(he_path)), ("IHC (Target)", mpimg.imread(ihc_path))]
        except Exception as exc:
            logger.error("Cannot show pair %s: %s", name, exc)
            continue
        fig, axes = plt.subplots(1, 2, figsize=(12, 6))
        for ax, (title, image) in zip(axes, panels):
            ax.imshow(image)
            ax.set_title(f"{title}: {name}")
            ax.axis("off")
        fig.tight_layout()
        plt.show()
        plt.close(fig)


__all__ = ["view_pairs"]
