"""Stitch extracted patches back into a whole-slide image.

The metadata file written with the patches holds the slide size, the patch
size, the stride and the position of every patch, all in pixels at the
extraction magnification. Reconstruction:

1. `load_metadata` reads that file;
2. `index_patch_files` finds the image of every patch ID;
3. `assemble_canvas` places the patches on an empty canvas. Overlapping patches
   are summed and averaged by `finalize_canvas`, others are pasted;
4. `save_pyramid` writes a tiled pyramidal TIFF with the pixel size.

Areas without a patch (glass that was not extracted) are white. Where patches
cover the slide, the original pixels are returned unchanged.

shortcut: the whole canvas is held in memory (3 bytes per pixel, 16 when patches
overlap); tile the canvas on disk for slides that do not fit.

"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image
from tqdm.auto import tqdm

from rocqipath._internal.logging import logger
from rocqipath.io.images import large_images
from rocqipath.io.output import safe_name

_PATCH_EXTENSIONS = (".png", ".tif", ".tiff", ".jpg", ".jpeg")


def load_metadata(extractor: Any, case_id: str) -> Dict[str, Any]:
    """Load a reversible extraction manifest for one case.

    Args:
        extractor (Any):
            Object whose ``output_dir`` holds ``patch_extraction/<case_id>``.
        case_id (str):
            Case to load.

    Returns:
        Dict[str, Any]:
            The parsed ``<case_id>_metadata.json``.

    Raises:
        FileNotFoundError:
            If the case was not extracted.

    """
    meta_path = os.path.join(
        extractor.output_dir,
        "patch_extraction",
        safe_name(case_id),
        f"{case_id}_metadata.json",
    )
    with open(meta_path, "r") as file:
        return json.load(file)


def patch_directory(extractor: Any, case_id: str, mode: str) -> str:
    """Resolve the directory that contains patches for a reconstruction mode.

    Args:
        extractor (Any):
            Object whose ``output_dir`` holds ``patch_extraction/<case_id>``.
        case_id (str):
            Case whose patches are wanted.
        mode (str):
            ``predicted_ihc`` selects the ``predicted_ihc`` subfolder; any other
            mode the case folder.

    Returns:
        str:
            Folder path.

    """
    base_folder = os.path.join(extractor.output_dir, "patch_extraction", safe_name(case_id))
    if mode.lower() == "predicted_ihc":
        return os.path.join(base_folder, "predicted_ihc")
    return base_folder


def index_patch_files(patch_dir: str) -> Dict[str, List[str]]:
    """Index patch images by the patch ID in their file names.

    The ID is the number after ``_patch_``. Names without ``_patch_``, as some
    prediction models write them, are listed under every number of at least six
    digits they contain.

    Args:
        patch_dir (str):
            Folder of patch images (PNG, JPEG or TIFF).

    Returns:
        Dict[str, List[str]]:
            Patch ID mapped to its files, sorted by name.

    """
    file_index: Dict[str, List[str]] = {}
    for filename in sorted(os.listdir(patch_dir)):
        if not filename.lower().endswith(_PATCH_EXTENSIONS):
            continue
        named = re.findall(r"_patch_(\d+)", filename, re.IGNORECASE)
        for patch_id in named[-1:] or re.findall(r"\d{6,}", filename):
            file_index.setdefault(patch_id, []).append(os.path.join(patch_dir, filename))
    return file_index


def _select_patch(candidates: List[str], case_id: str, tag: str, mode: str) -> Optional[str]:
    """Choose the file of one patch among files with the same patch ID.

    Args:
        candidates (List[str]):
            Files from `index_patch_files`.
        case_id (str):
            Case ID, preferred in the name when several predictions remain.
        tag (str):
            Stain wanted, as written in ``<case>_<stain>_patch_<id>``.
        mode (str):
            Reconstruction mode. In the ``predicted_ihc`` folder every file is a
            prediction, so any name is accepted there.

    Returns:
        str or None:
            The file, or ``None`` when only patches of another stain exist.

    """
    names = {path: os.path.basename(path).lower() for path in candidates}
    exact = [path for path, name in names.items() if f"_{tag}_patch_" in name]
    if mode.lower() != "predicted_ihc":  # never fill in with another stain
        exact = exact or [path for path, name in names.items() if "_patch_" not in name]
        return exact[0] if exact else None
    of_case = [path for path, name in names.items() if case_id.lower() in name]
    return next(iter(exact or of_case or candidates), None)


def assemble_canvas(
    dimensions: Tuple[int, int],
    patches: List[Dict[str, Any]],
    file_index: Dict[str, List[str]],
    *,
    case_id: str,
    tag: str,
    mode: str,
    overlapping: bool,
) -> Tuple[np.ndarray, Optional[np.ndarray], int, int]:
    """Place every readable patch onto a direct-paste or averaging canvas.

    Args:
        dimensions (Tuple[int, int]):
            Canvas ``(width, height)``.
        patches (List[Dict[str, Any]]):
            Patch records with ``id`` and ``coordinates``; records missing either
            are skipped.
        file_index (Dict[str, List[str]]):
            Patch ID mapped to candidate files, from :func:`index_patch_files`.
        case_id (str):
            Case ID, used to pick between several candidate files.
        tag (str):
            Stain whose patches are placed.
        mode (str):
            Reconstruction mode, shown on the progress bar.
        overlapping (bool):
            Sum patches into a float canvas for averaging instead of pasting onto
            white.

    Returns:
        Tuple[np.ndarray, Optional[np.ndarray], int, int]:
            ``(canvas, counts, placed, missing)``; ``counts`` is ``None`` when not
            overlapping. Missing, unreadable and wrongly
            sized patches count as missing and are logged.

    """
    width, height = dimensions
    if overlapping:
        canvas = np.zeros((height, width, 3), dtype=np.float32)
        counts: Optional[np.ndarray] = np.zeros((height, width, 1), dtype=np.float32)
    else:
        canvas = np.full((height, width, 3), 255, dtype=np.uint8)
        counts = None

    placed = missing = 0
    for patch in tqdm(patches, desc=f"Assembling [{mode}]"):
        coords, patch_id = patch.get("coordinates"), patch.get("id")
        if coords is None or patch_id is None:
            continue
        x, y = int(coords[0]), int(coords[1])
        chosen = _select_patch(file_index.get(patch_id, []), case_id, tag, mode)
        if chosen is None:
            logger.warning(f"Missing patch {patch_id}")
            missing += 1
            continue
        try:
            with large_images(), Image.open(chosen) as image:
                array = np.array(image.convert("RGB"))
            patch_height, patch_width = array.shape[:2]
            if overlapping:
                canvas[y : y + patch_height, x : x + patch_width] += array.astype(np.float32)
                counts[y : y + patch_height, x : x + patch_width] += 1.0
            else:
                canvas[y : y + patch_height, x : x + patch_width] = array
            placed += 1
        except Exception as exc:
            logger.error(f"Cannot open {chosen}: {exc}")
            missing += 1
    return canvas, counts, placed, missing


def finalize_canvas(
    canvas: np.ndarray,
    counts: Optional[np.ndarray],
    overlapping: bool,
) -> np.ndarray:
    """Average overlapping pixels or return the direct-paste canvas.

    Args:
        canvas (np.ndarray):
            Canvas from :func:`assemble_canvas`.
        counts (Optional[np.ndarray]):
            Per-pixel patch counts; ``None`` when not overlapping.
        overlapping (bool):
            Whether ``canvas`` holds sums to average.

    Returns:
        np.ndarray:
            RGB ``uint8`` canvas; pixels no patch covered are white. ``canvas``
            and ``counts`` are changed in the process.

    """
    if not overlapping:
        return canvas
    canvas[counts[..., 0] == 0] = 255
    counts[counts == 0] = 1.0
    np.divide(canvas, counts, out=canvas)  # in place: a second canvas may not fit in memory
    return np.rint(canvas, out=canvas).astype(np.uint8)


def save_pyramid(array: np.ndarray, output_path: str, mpp: Tuple[float, float]) -> None:
    """Write an RGB array as a tiled pyramidal LZW TIFF.

    Args:
        array (np.ndarray):
            RGB ``uint8`` array.
        output_path (str):
            Destination TIFF (512 px tiles, LZW).
        mpp (Tuple[float, float]):
            Pixel size along x and y in micrometres, stored in the file.

    """
    import pyvips

    from rocqipath.io.vips import tiff_size_options

    height, width = array.shape[:2]
    vips_image = pyvips.Image.new_from_memory(array, width, height, 3, "uchar")
    vips_image.tiffsave(
        output_path,
        tile=True,
        tile_width=512,
        tile_height=512,
        pyramid=True,
        compression="lzw",
        Q=99,
        xres=1000.0 / mpp[0],
        yres=1000.0 / mpp[1],
        **tiff_size_options(vips_image),
    )
