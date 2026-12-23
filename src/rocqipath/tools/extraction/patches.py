"""Save matching patch pairs from a reference slide and its aligned slide.

The two slides show the same tissue in the same position (the output of
`rocqipath.align`), so a window at the same place in both gives a pixel-matched
pair for training or analysis. For every pair of slides:

1. both magnifications are resolved. The aligned slide covers the same area as
   the reference, so its magnification follows from the ratio of the two image
   sizes unless it is set explicitly;
2. the slides must have the same size at ``target_magnification``, within
   ``dimension_tolerance``;
3. a square window moves over the reference slide in steps of ``stride``. At
   the right and bottom edge it is cut to what is left of the slide;
4. a window is kept when at least ``tissue_threshold`` of its reference pixels
   are darker than 235 (grey, 0 to 255). The same window of the aligned slide
   is saved with it.

Coordinates are pixels at the target magnification. Files go to
``<output_dir>/patch_extraction/<case>/``: one PNG per slide and window,
``<case>_<stain>_patch_<id>.png``, and ``<case>_metadata.json`` with the
position of every patch. `rocqipath.tools.extraction.reversible` rebuilds a
slide from them.

"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from tqdm.auto import tqdm

from rocqipath._internal.logging import logger
from rocqipath.io.discovery import discover_matching_files, find_aligned_wsi
from rocqipath.io.magnification import build_magnification_plan, slide_mpp
from rocqipath.io.output import OutputLayout
from rocqipath.io.slide import SlideReader
from rocqipath.tools.extraction.config import ExtractPatchesConfig
from rocqipath.tools.tissue.masks import pil_is_tissue
from rocqipath.utils.exceptions import ExtractionError


def save_case_patches(
    case_id: str,
    readers: Mapping[str, SlideReader],
    output_dir: str,
    *,
    patch_size: int,
    stride: int,
    tissue_threshold: float,
    metadata: Optional[Dict[str, Any]] = None,
) -> int:
    """Walk a window over the first slide and save it from every slide.

    Patches listed in the metadata of an earlier run of the same case are
    deleted first, so the folder never mixes patches of two runs.

    Args:
        case_id (str):
            Case name; starts every file name.
        readers (Mapping[str, SlideReader]):
            Stain name mapped to an open slide with its magnification
            configured. The first one is the reference that decides which
            windows are tissue.
        output_dir (str):
            Output root.
        patch_size (int):
            Window edge in target-magnification pixels.
        stride (int):
            Step in target-magnification pixels. Smaller than ``patch_size``
            gives overlapping patches; larger leaves gaps.
        tissue_threshold (float):
            Smallest tissue fraction of a kept window, from 0 to 1.
        metadata (Dict[str, Any], optional):
            Extra entries for the metadata file.

    Returns:
        int:
            Number of windows saved.

    """
    reference = next(iter(readers.values()))
    width, height = reference.target_dimensions
    plan = reference.plan
    mpp_x, mpp_y, mpp_source = slide_mpp(reference.properties, plan.base_magnification)
    scale = plan.level0_per_target_pixel
    case_dir = OutputLayout(output_dir).item_dir("patch_extraction", case_id)
    metadata_path = case_dir / f"{case_id}_metadata.json"
    _remove_previous_patches(metadata_path)

    patches: List[Dict[str, Any]] = []
    windows = [(x, y) for y in range(0, height, stride) for x in range(0, width, stride)]
    for x, y in tqdm(windows, desc=case_id, unit="patch", leave=False):
        size = min(patch_size, width - x), min(patch_size, height - y)
        first = reference.read_at_magnification((x, y), size).convert("RGB")
        if not pil_is_tissue(first, threshold=tissue_threshold):
            continue
        patch_id = f"{len(patches) + 1:06d}"
        record: Dict[str, Any] = {"id": patch_id, "coordinates": (x, y), "size": size}
        for name, reader in readers.items():
            image = (
                first
                if reader is reference
                else reader.read_at_magnification((x, y), size).convert("RGB")
            )
            path = case_dir / f"{case_id}_{name}_patch_{patch_id}.png"
            image.save(path, compression=None)
            record[f"{name}_path"] = str(path)
        patches.append(record)

    metadata_path.write_text(
        json.dumps(
            {
                "case_id": case_id,
                "dimensions": (width, height),
                "patch_size": patch_size,
                "stride": stride,
                "target_magnification": plan.target_magnification,
                "mpp_x": mpp_x * scale,
                "mpp_y": mpp_y * scale,
                "mpp_source": mpp_source,
                **(metadata or {}),
                "extraction_mode": "sliding",
                "patches": patches,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return len(patches)


def _remove_previous_patches(metadata_path: Path) -> None:
    """Delete the patches an earlier run recorded, and its metadata file.

    Args:
        metadata_path (Path):
            ``<case>_metadata.json`` of the case; nothing happens when missing.
            Only files it lists, in its own folder, are deleted.

    """
    try:
        previous = json.loads(metadata_path.read_text(encoding="utf-8"))["patches"]
        names = [Path(v).name for p in previous for k, v in p.items() if k.endswith("_path")]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return
    for name in names:
        (metadata_path.parent / name).unlink(missing_ok=True)
    metadata_path.unlink()


def _extract_case_patches(
    case_id: str,
    reference_path: str,
    target_path: str,
    cfg: ExtractPatchesConfig,
    output_dir: str,
) -> Dict[str, Any]:
    """Extract the patch pairs of one reference slide and its aligned slide.

    Opens its own readers, so cases can run in parallel threads.

    Args:
        case_id (str):
            Case name, usually ``<sample>_<biomarker>``.
        reference_path (str):
            Reference slide.
        target_path (str):
            Aligned slide.
        cfg (ExtractPatchesConfig):
            Settings.
        output_dir (str):
            Output root.

    Returns:
        Dict[str, Any]:
            ``{"case_id", "status": "processed", "n_patches"}``.

    Raises:
        ValueError:
            If a magnification is unknown, or the slides do not cover the same
            area.

    """
    with SlideReader(reference_path) as reference, SlideReader(target_path) as target:
        ref_plan = reference.configure_magnification(
            cfg.target_magnification, cfg.reference_source_magnification
        )
        if cfg.target_source_magnification is None:
            width_scale = target.dimensions[0] / reference.dimensions[0]
            height_scale = target.dimensions[1] / reference.dimensions[1]
            if abs(width_scale - height_scale) > cfg.dimension_tolerance:
                raise ValueError(
                    "Cannot infer aligned-image magnification because its width and height "
                    f"scales disagree: width_scale={width_scale:.6f}, "
                    f"height_scale={height_scale:.6f}."
                )
            target_plan = target.plan = build_magnification_plan(
                ref_plan.base_magnification * (width_scale + height_scale) / 2,
                cfg.target_magnification,
                target.level_downsamples,
            )
        else:
            target_plan = target.configure_magnification(
                cfg.target_magnification, cfg.target_source_magnification
            )
        for name, plan in ((cfg.reference_name, ref_plan), (cfg.moving_name, target_plan)):
            logger.info(
                f"{case_id} | {name}: {plan.base_magnification:g}x -> "
                f"{plan.target_magnification:g}x (level {plan.level}, resize {plan.resize_factor:.4f})"
            )

        (w, h), (target_w, target_h) = reference.target_dimensions, target.target_dimensions
        if max(abs(target_w - w) / w, abs(target_h - h) / h) > cfg.dimension_tolerance:
            raise ValueError(
                f"Reference and moving slides differ at {cfg.target_magnification:g}x: "
                f"{w}x{h} versus {target_w}x{target_h} "
                f"(tolerance={cfg.dimension_tolerance:.1%})."
            )
        count = save_case_patches(
            case_id,
            {cfg.reference_name: reference, cfg.moving_name: target},
            output_dir,
            patch_size=cfg.patch_size,
            stride=cfg.stride,
            tissue_threshold=cfg.tissue_threshold,
            metadata={
                "reference_base_magnification": ref_plan.base_magnification,
                "reference_read_level": ref_plan.level,
                "target_base_magnification": target_plan.base_magnification,
                "target_read_level": target_plan.level,
                "reference_channel": cfg.reference_name,
                "target_channel": cfg.moving_name,
            },
        )
    return {"case_id": case_id, "status": "processed", "n_patches": count}


def _reference_for(biomarker: str, paths: List[str]) -> Optional[str]:
    """Pick the reference slide of one biomarker among slides of one sample.

    Args:
        biomarker (str):
            Biomarker being processed.
        paths (List[str]):
            Reference slides with the same sample ID.

    Returns:
        str or None:
            The only slide, or the only one inside a folder named after the
            biomarker (as in the ``<biomarker>/he/`` layout of `rocqipath.align`
            inputs). ``None`` when the choice is ambiguous.

    """
    if len(paths) > 1:
        paths = [p for p in paths if biomarker.lower() in Path(p.lower()).parts]
    return paths[0] if len(paths) == 1 else None


def run_patch_extraction(
    reference_dir: str,
    aligned_dir: str,
    output_dir: str,
    cfg: ExtractPatchesConfig,
) -> Dict[str, Any]:
    """Pair reference slides with aligned slides on disk and extract patches.

    Every reference slide is combined with every biomarker. A combination
    without an aligned slide is recorded as skipped, since not every sample has
    every marker.

    Args:
        reference_dir (str):
            Folder searched recursively for files matching
            ``cfg.reference_pattern``.
        aligned_dir (str):
            Folder holding ``<biomarker>/<sample>_<reference_name>/*.ome.tif*``
            or ``<sample>_<biomarker>/*.ome.tif*``.
        output_dir (str):
            Output root.
        cfg (ExtractPatchesConfig):
            Settings. Empty ``biomarker_folders`` uses every subfolder of
            ``aligned_dir``.

    Returns:
        Dict[str, Any]:
            As `extract_case_patches`.

    Raises:
        ExtractionError:
            If no case was extracted.

    """
    references: Dict[str, List[str]] = {}
    pattern = re.compile(cfg.reference_pattern, re.IGNORECASE)
    for sample_id, path in discover_matching_files(reference_dir, pattern):
        references.setdefault(sample_id, []).append(path)
    if not references:
        raise ExtractionError(
            f"No reference slides under {reference_dir} match reference_pattern "
            f"{cfg.reference_pattern}"
        )
    biomarkers = list(cfg.biomarker_folders) or sorted(
        entry.name for entry in os.scandir(aligned_dir) if entry.is_dir()
    )

    cases: List[Tuple[str, str, str]] = []
    results: List[Dict[str, Any]] = []
    for sample_id, paths in references.items():
        for biomarker in biomarkers:
            case_id = f"{sample_id}_{biomarker}"
            aligned = find_aligned_wsi(
                aligned_dir,
                biomarker,
                sample_id,
                cfg.reference_name,
                priority_keywords=(biomarker.lower(), "ihc", "aligned"),
                sort_mode="lexical",
                resolve=False,
            )
            reference = _reference_for(biomarker, paths)
            if aligned is None:
                reason, status = "aligned target not found", "skipped"
            elif reference is None:
                reason, status = f"several reference slides: {', '.join(paths)}", "failed"
            else:
                cases.append((case_id, reference, aligned))
                continue
            logger.error(f"{case_id} {status}: {reason}")
            results.append({"case_id": case_id, "status": status, "reason": reason})
    return extract_case_patches(cases, output_dir, cfg, results)


def extract_case_patches(
    cases: List[Tuple[str, str, str]],
    output_dir: str,
    cfg: ExtractPatchesConfig,
    results: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Extract patch pairs for explicit pairs of slides.

    Cases run in ``cfg.max_workers`` threads; most of the time goes into
    reading slides and writing PNGs, which threads can do side by side. A case
    that fails does not stop the others.

    Args:
        cases (List[Tuple[str, str, str]]):
            ``(case_id, reference slide, aligned slide)`` per case.
        output_dir (str):
            Output root.
        cfg (ExtractPatchesConfig):
            Settings.
        results (List[Dict[str, Any]], optional):
            Records of cases already skipped or failed, to include.

    Returns:
        Dict[str, Any]:
            ``processed``, ``skipped`` and ``failed`` counts, and ``cases``
            with ``case_id``, ``status`` and ``n_patches`` or ``reason``.

    Raises:
        ExtractionError:
            If no case was extracted.

    """
    results = list(results or [])
    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.max_workers) as pool:
        futures = {
            pool.submit(_extract_case_patches, *case, cfg, output_dir): case[0] for case in cases
        }
        for future in concurrent.futures.as_completed(futures):
            case_id = futures[future]
            try:
                result = future.result()
                logger.info(f"{case_id}: {result['n_patches']} patches saved")
                if not result["n_patches"]:
                    logger.warning(f"{case_id}: no window reached tissue_threshold")
            except Exception as exc:
                logger.error(f"{case_id}: {exc}")
                result = {"case_id": case_id, "status": "failed", "reason": str(exc)}
            results.append(result)
    results.sort(key=lambda result: result["case_id"])

    counts = {
        status: sum(result["status"] == status for result in results)
        for status in ("processed", "skipped", "failed")
    }
    logger.info(", ".join(f"{status}: {count}" for status, count in counts.items()))
    if not counts["processed"]:
        details = "; ".join(f"{r['case_id']}: {r['reason']}" for r in results) or "no slide pairs"
        raise ExtractionError(f"Patch extraction gave no patches ({details})")
    return {**counts, "cases": results}
