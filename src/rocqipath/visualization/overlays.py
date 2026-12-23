"""Overlay the masks of several IHC markers on patches of one or many cases.

Expected folders, for one case and for a folder of cases::

    case01/HE/p1.png        cases/case01/HE/p1.png
    case01/CD8/p1.png       cases/case01/CD8/p1.png
                            cases/case02/...

Subfolder names match the marker keys in any letter case. A patch is used when
every marker needed by ``combinations`` has a file with exactly the same name;
the files must have the same pixel size, because masks are laid over each other
without any registration.

For each patch the marker masks are computed
(`rocqipath.visualization.overlay_masks`) and each combination is saved as
``<output_dir>/visualization/<case>/<patch>_<base>_<overlays>_composite.png``
and/or ``..._grid.png``. A figure that already exists is kept when it was drawn
from the same files with the same settings.

"""

from __future__ import annotations

import concurrent.futures
import random
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

from rocqipath._internal.logging import logger
from rocqipath.io.discovery import IMAGE_EXTENSIONS
from rocqipath.io.output import OutputLayout
from rocqipath.utils.exceptions import ExtractionError
from rocqipath.visualization.config import OverlayConfig
from rocqipath.visualization.figure_helpers import figure_key, is_current
from rocqipath.visualization.overlay_figures import _save_composite_figure, _save_grid_figure
from rocqipath.visualization.overlay_masks import _build_composite, _marker_mask

__all__ = ["find_cases", "process_ihc_overlay"]


def _marker_dir(case_dir: Path, marker: str) -> Optional[Path]:
    """Find the subfolder of a marker, ignoring letter case.

    Args:
        case_dir (Path):
            Case folder.
        marker (str):
            Marker key, e.g. ``"cd8"`` for a folder named ``CD8``.

    Returns:
        Path or None:
            The subfolder, or ``None``.

    """
    return next(
        (p for p in sorted(case_dir.iterdir()) if p.is_dir() and p.name.lower() == marker.lower()), None
    )


def find_cases(folder: Path, cfg: OverlayConfig) -> Tuple[List[Path], bool]:
    """Find the case folders in an input folder.

    Args:
        folder (Path):
            One case, or a folder of cases.
        cfg (OverlayConfig):
            Its marker keys tell which subfolders belong to a case.

    Returns:
        Tuple[List[Path], bool]:
            The case folders, and whether ``folder`` itself is the only case.

    Raises:
        ExtractionError:
            If no folder with a marker subfolder is found.

    """

    def is_case(path: Path) -> bool:
        """Tell whether ``path`` holds a subfolder for any marker.

        Args:
            path (Path):
                File or folder.

        Returns:
            bool:
                ``True`` for a case folder.

        """
        return path.is_dir() and any(_marker_dir(path, marker) for marker in cfg.markers)

    if is_case(folder):
        return [folder], True
    cases = [path for path in sorted(folder.iterdir()) if is_case(path)] if folder.is_dir() else []
    if not cases:
        raise ExtractionError(
            f"No case folder with a subfolder for any of {sorted(cfg.markers)} found in {folder}"
        )
    return cases, False


def _process_single_case(case_dir: Path, cfg: OverlayConfig, output_dir: str) -> Dict[str, Any]:
    """Draw the figures of one case.

    A case without a needed marker folder, or without a patch name common to all
    markers, is skipped with a warning.

    Args:
        case_dir (Path):
            Case folder; its name becomes the output folder.
        cfg (OverlayConfig):
            Settings.
        output_dir (str):
            Output root.

    Returns:
        dict:
            ``patches_processed``, ``figures_saved`` (drawn now),
            ``empty_markers`` (markers with an empty mask on every patch),
            ``skipped`` (reason, or ``None``) and ``figures`` (paths of all
            figures of this run, drawn now or kept).

    Raises:
        ExtractionError:
            If the files of one patch differ in size.

    """
    summary: Dict[str, Any] = {
        "patches_processed": 0, "figures_saved": 0, "empty_markers": [], "skipped": None, "figures": []
    }
    needed = sorted({key for combo in cfg.combinations for key in (combo.base, *combo.overlays)})
    folders = {marker: _marker_dir(case_dir, marker) for marker in needed}
    missing = [marker for marker, folder in folders.items() if folder is None]
    names = [] if missing else sorted(
        set.intersection(
            *({p.name for p in d.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS} for d in folders.values())
        )
    )
    if not names:
        summary["skipped"] = (
            f"no folder for marker {', '.join(missing)}" if missing
            else "no patch file name is shared by all marker folders"
        )
        logger.error(f"Case {case_dir.name} skipped: {summary['skipped']}")
        return summary
    if 0 < cfg.patches_per_case < len(names):
        names = sorted(random.Random(0).sample(names, cfg.patches_per_case))

    # Masks that no figure shows need not be checked for being empty.
    shown = {marker for combo in cfg.combinations for marker in combo.overlays}
    if cfg.base_render_mode == "mask" or cfg.plot_mode != "composite":
        shown |= {combo.base for combo in cfg.combinations}
    empty = set(shown)
    kinds = ("composite", "grid") if cfg.plot_mode == "both" else (cfg.plot_mode,)
    save_dir = OutputLayout(output_dir).item_dir("visualization", case_dir.name)

    for name in names:
        files = {marker: folders[marker] / name for marker in needed}
        images = {marker: np.array(Image.open(path).convert("RGB")) for marker, path in files.items()}
        if len({image.shape for image in images.values()}) > 1:
            sizes = {marker: image.shape[1::-1] for marker, image in images.items()}
            raise ExtractionError(f"Case {case_dir.name}, patch {name}: image sizes differ: {sizes}")
        masks = {marker: _marker_mask(images[marker], cfg.markers[marker]) for marker in needed}
        empty -= {marker for marker in empty if masks[marker].any()}
        summary["patches_processed"] += 1

        for combo in cfg.combinations:
            markers = [combo.base, *combo.overlays]
            settings = [asdict(cfg.markers[marker]) for marker in markers]
            for kind in kinds:
                path = save_dir / f"{Path(name).stem}_{'_'.join(markers)}_{kind}.png"
                key = figure_key([files[m] for m in markers], settings, cfg.base_render_mode, cfg.dpi, kind)
                summary["figures"].append(path)
                if cfg.skip_existing and is_current(path, key):
                    continue
                composite = _build_composite(images, masks, combo, cfg)
                if kind == "composite":
                    _save_composite_figure(composite, path, cfg, key)
                else:
                    _save_grid_figure(masks, composite, combo, cfg, path, key)
                summary["figures_saved"] += 1

    summary["empty_markers"] = sorted(empty)
    for marker in summary["empty_markers"]:
        profile = cfg.markers[marker]
        logger.warning(
            f"Case {case_dir.name}: the mask of marker {marker!r} is empty on all "
            f"{len(names)} patches. No pixel matches hue_range={tuple(profile.hue_range)} with "
            f"sat_min={profile.sat_min}; for H&E use hue_range=(110, 179)."
        )
    return summary


def process_ihc_overlay(cases: List[Path], cfg: OverlayConfig, output_dir: str) -> Dict[Path, Dict[str, Any]]:
    """Draw the overlay figures of several cases.

    Args:
        cases (list of Path):
            Case folders from `find_cases`, with different names.
        cfg (OverlayConfig):
            Settings. With ``max_workers`` above 1, cases run in parallel
            threads.
        output_dir (str):
            Output root; figures go to ``<output_dir>/visualization/<case>/``.

    Returns:
        Dict[Path, dict]:
            For each case folder: ``patches_processed``, ``figures_saved``,
            ``empty_markers``, ``skipped`` and ``figures``.

    Raises:
        ExtractionError:
            If the files of one patch differ in size.

    """
    if cfg.max_workers == 1:  # stay on the main thread, which plot windows need
        return {case: _process_single_case(case, cfg, output_dir) for case in cases}
    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.max_workers) as pool:
        return dict(zip(cases, pool.map(lambda case: _process_single_case(case, cfg, output_dir), cases)))
