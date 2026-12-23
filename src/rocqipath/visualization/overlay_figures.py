"""Save the composite and the grid figure of a marker overlay.

Both writers put a key in the PNG so that a later run can tell whether the file
is current; see `rocqipath.visualization.figure_helpers`.

"""

from __future__ import annotations

from pathlib import Path
from typing import Dict

import matplotlib.pyplot as plt
import numpy as np

from rocqipath.visualization.config import OverlayCombo, OverlayConfig
from rocqipath.visualization.figure_helpers import save_figure


def _save_composite_figure(composite: np.ndarray, path: Path, cfg: OverlayConfig, key: str) -> None:
    """Save the composite alone, without axes or margins.

    Args:
        composite (np.ndarray):
            RGB composite of one patch.
        path (Path):
            Destination file.
        cfg (OverlayConfig):
            ``dpi`` (the image is 6 inches wide) and ``show_plot``.
        key (str):
            Result of `rocqipath.visualization.figure_helpers.figure_key`.

    """
    fig, ax = plt.subplots(figsize=(6, 6), dpi=cfg.dpi)
    ax.imshow(composite)
    ax.axis("off")
    fig.tight_layout(pad=0)
    if cfg.show_plot:
        plt.show()
    save_figure(fig, path, cfg.dpi, key, pad_inches=0)


def _save_grid_figure(
    masks: Dict[str, np.ndarray],
    composite: np.ndarray,
    combo: OverlayCombo,
    cfg: OverlayConfig,
    path: Path,
    key: str,
) -> None:
    """Save one panel per marker mask (white is stained), then the composite.

    Args:
        masks (dict of str to np.ndarray):
            Boolean masks by marker key.
        composite (np.ndarray):
            RGB composite of the same patch.
        combo (OverlayCombo):
            Panel order: base, then the overlays.
        cfg (OverlayConfig):
            ``dpi``, ``show_plot`` and the marker labels used as titles.
        path (Path):
            Destination file.
        key (str):
            Result of `rocqipath.visualization.figure_helpers.figure_key`.

    """
    markers = [combo.base, *combo.overlays]
    fig, axes = plt.subplots(1, len(markers) + 1, figsize=(4 * len(markers) + 4, 4), dpi=cfg.dpi)
    for ax, marker in zip(axes, markers):
        ax.imshow(masks[marker], cmap="gray", vmin=0, vmax=1)
        ax.set_title(cfg.markers[marker].label)
    axes[-1].imshow(composite)
    axes[-1].set_title("Composite")
    for ax in axes:
        ax.axis("off")
    fig.tight_layout()
    if cfg.show_plot:
        plt.show()
    save_figure(fig, path, cfg.dpi, key)
