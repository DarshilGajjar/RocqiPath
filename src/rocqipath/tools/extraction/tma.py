"""Extract matching cores from tissue-microarray (TMA) slides.

A TMA block is stained several times: one H&E slide and one slide per IHC
marker, each showing the same grid of round tissue cores. This module finds
the cores and saves core *n* of every stain under the same number, so stains
can be compared core by core.

Steps:

1. `discover_pairs` groups the slides by sample ID and stain, both read from
   the file names (``TMA01_HE.svs``, ``TMA01_CD8.svs``);
2. `get_reference_boxes` finds the cores on the H&E slide;
3. `extract_stain_cores` finds the cores on each IHC slide too and uses them
   when they agree with the H&E cores. Otherwise the H&E boxes are used, or
   the slide's own boxes if ``fallback_to_he`` is off;
4. the cores are cut at ``target_magnification``
   (`rocqipath.tools.extraction.engine`).

The slides are not registered to each other. H&E boxes used on another slide
are correct only as far as both slides were scanned at the same position; run
`rocqipath.align` first when they were not.

Files go to ``<output_dir>/tissue_extraction/<slide>/``: ``core_001.tif``,
``core_001_preview.jpg`` and ``core_001_manifest.json`` per core, and one
``<sample>_<stain>_manifest.json`` per slide.

This module is the engine behind `rocqipath.extract_tma`::

    import rocqipath as rp

    rp.extract_tma("./data/tma", "./results", min_circularity=0.60, stains=["HE", "CD8"])

"""

from __future__ import annotations

__all__ = [
    "ExtractTMAConfig",
    "run_tma_extraction_pipeline",
    "discover_pairs",
    "get_reference_boxes",
    "enhance_ihc_thumbnail",
    "extract_stain_cores",
]

import re
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from rocqipath._internal.console import print_summary_table
from rocqipath._internal.logging import configure_logging, logger
from rocqipath.io.discovery import is_wsi_file
from rocqipath.io.manifest import write_slide_manifest
from rocqipath.io.naming import (
    DEFAULT_HE_KEYWORDS,
    DEFAULT_IHC_KEYWORDS,
    extract_sample_id,
    stain_regex,
)
from rocqipath.io.output import OutputLayout
from rocqipath.io.slide import slide_calibration
from rocqipath.tools.extraction.config import ExtractTMAConfig
from rocqipath.tools.extraction.engine import extract_boxes, require_pyvips
from rocqipath.tools.tissue.detection import _detect_regions, _load_thumbnail
from rocqipath.utils.exceptions import ExtractionError


def enhance_ihc_thumbnail(rgb: np.ndarray, cfg: ExtractTMAConfig) -> np.ndarray:
    """Raise the contrast of a pale IHC thumbnail before thresholding.

    Weakly stained cores can be nearly as bright as the glass. Local contrast
    is raised with CLAHE on the lightness channel, then brown (DAB) pixels are
    made 1.5 times more saturated. Only detection uses the result; saved cores
    keep their original colours.

    Args:
        rgb (np.ndarray):
            RGB ``uint8`` thumbnail of shape ``(height, width, 3)``.
        cfg (ExtractTMAConfig):
            Provides ``clahe_clip_limit`` and ``clahe_tile_size``.

    Returns:
        np.ndarray:
            Enhanced RGB ``uint8`` image of the same shape.

    """
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
    lightness, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=cfg.clahe_clip_limit, tileGridSize=cfg.clahe_tile_size)
    enhanced = cv2.cvtColor(cv2.merge([clahe.apply(lightness), a, b]), cv2.COLOR_LAB2RGB)

    hsv = cv2.cvtColor(enhanced, cv2.COLOR_RGB2HSV).astype(np.float32)
    h_ch, s_ch, v_ch = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    # OpenCV hues run from 0 to 179, so 5-22 is 10-44 degrees: orange to brown.
    mask = (h_ch >= 5) & (h_ch <= 22) & (s_ch >= 40) & (v_ch >= 40) & (v_ch <= 220)
    s_ch[mask] = np.clip(s_ch[mask] * 1.5, 0, 255)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB)


def _is_he(label: str) -> bool:
    """Whether a stain label means H&E (``HE``, ``H&E``, ``HnE``, ``H-E``, ...)."""
    return re.sub(r"[^a-z0-9]", "", label.lower()) in {"he", "hne"}


def _classify_stain(filename: str, labels: Sequence[str]) -> Optional[Tuple[str, str]]:
    """Find the stain named in a file name.

    IHC markers are tried before H&E, longer names before shorter ones.
    See `rocqipath.io.naming.stain_regex` for what counts as a match.

    Args:
        filename (str):
            File name of the slide.
        labels (Sequence[str]):
            IHC markers requested by the user, for markers that are not in the
            built-in list.

    Returns:
        tuple or None:
            ``(stain label, matched user label or "")``. The label of an H&E
            slide is ``"HnE"``. ``None`` when no stain is recognised.

    """
    name = Path(filename).stem
    for keyword in sorted(DEFAULT_IHC_KEYWORDS, key=len, reverse=True):
        if re.search(stain_regex(keyword), name, re.IGNORECASE):
            return keyword.upper(), ""
    for label in sorted(labels, key=len, reverse=True):
        if re.search(stain_regex(label, separators=True), name, re.IGNORECASE):
            return label, label
    for keyword in DEFAULT_HE_KEYWORDS:
        if re.search(stain_regex(keyword), name, re.IGNORECASE):
            return "HnE", ""
    return None


def discover_pairs(
    input_dir: str, stain_labels: Sequence[str] = ()
) -> Tuple[Dict[str, Dict[str, Path]], List[Dict[str, str]]]:
    """Group the slides of a folder into blocks by sample ID.

    Args:
        input_dir (str):
            Folder searched recursively for slides. ``tissue_extraction``
            folders below it hold extracted cores and are left out.
        stain_labels (Sequence[str]):
            Requested stains. They make markers outside the built-in list
            recognisable in file names.

    Returns:
        tuple:
            ``(blocks, failed)``. ``blocks`` maps each sample ID to its slides
            by stain label (``"HnE"`` or the marker). ``failed`` lists slides
            that were left out, as ``{"case_id", "reason"}``: no stain was
            recognised, or the sample already has a slide of that stain.

    """
    labels = [label for label in stain_labels if label.lower() != "all" and not _is_he(label)]
    blocks: Dict[str, Dict[str, Path]] = {}
    failed: List[Dict[str, str]] = []
    root = Path(input_dir)
    for path in sorted(root.rglob("*")):
        if not path.is_file() or not is_wsi_file(path):
            continue
        if "tissue_extraction" in path.relative_to(root).parts:
            continue
        found = _classify_stain(path.name, labels)
        if found is None:
            reason = (
                "no stain recognised in the file name; write H&E as _HE, or name the marker in stains="
            )
            failed.append({"case_id": path.name, "reason": reason})
            continue
        stain, custom = found
        block = blocks.setdefault(extract_sample_id(path.name, (custom,) if custom else ()), {})
        if stain in block:
            reason = f"{path} has the same sample and stain as {block[stain]}, which was used"
            failed.append({"case_id": path.name, "reason": reason})
        else:
            block[stain] = path
    for entry in failed:
        logger.error(f"Skipping {entry['case_id']}: {entry['reason']}")
    return blocks, failed


def get_reference_boxes(
    he_path: Path, cfg: ExtractTMAConfig
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Detect the cores on the H&E slide of a block.

    Args:
        he_path (Path):
            H&E slide.
        cfg (ExtractTMAConfig):
            Detector, detection magnification and shape limits.

    Returns:
        tuple:
            ``(boxes, rejected)``: relative boxes in reading order, and the
            candidates the semantic detector refused with their reasons
            (always empty for the Otsu detector).

    """
    if cfg.detector == "semantic":
        from rocqipath.tools.tissue.semantic import semantic_regions

        boxes, rejected = semantic_regions(he_path, cfg, strict_circles=cfg.only_circles)
        for box in boxes:  # the same boxes are cut from every stain, so no H&E outline applies
            del box["_component_mask"], box["polygon_relative"]
        return boxes, rejected
    return _detect_cores(he_path, cfg, enhance=False), []


def _detect_cores(path: Path, cfg: ExtractTMAConfig, enhance: bool) -> List[Dict[str, float]]:
    """Detect cores on one slide by Otsu threshold.

    Args:
        path (Path):
            Slide file.
        cfg (ExtractTMAConfig):
            Detection settings.
        enhance (bool):
            Apply `enhance_ihc_thumbnail` first.

    Returns:
        List[Dict[str, float]]:
            Relative boxes in reading order.

    """
    magnification = slide_calibration(path, cfg.source_magnification).magnification
    thumbnail = _load_thumbnail(path, cfg.detection_magnification, magnification)
    if enhance:
        thumbnail = enhance_ihc_thumbnail(thumbnail, cfg)
    return _detect_regions(
        thumbnail, cfg.min_area_fraction, cfg.min_circularity if cfg.only_circles else 0.0
    )


def _same_layout(boxes: List[Dict[str, Any]], reference: List[Dict[str, Any]]) -> bool:
    """Whether core *n* of one slide is core *n* of the other.

    Equal counts are not enough: if each slide misses a different core, every
    core in between gets the number of its neighbour. Both layouts are measured
    in core widths, the common shift between the slides is removed, and each
    core must then lie closest to the reference core of the same number.

    Args:
        boxes (List[Dict[str, Any]]):
            Relative boxes of the IHC slide.
        reference (List[Dict[str, Any]]):
            Relative boxes of the H&E slide.

    Returns:
        bool:
            ``True`` when the counts match and the numbering agrees.

    """
    if len(boxes) != len(reference):
        return False

    def centres(found: List[Dict[str, Any]]) -> np.ndarray:
        """Return box centres in units of the median box size."""
        size = np.median([(b["rw"], b["rh"]) for b in found], axis=0)
        return np.array([(b["rx"] + b["rw"] / 2, b["ry"] + b["rh"] / 2) for b in found]) / size

    ours, theirs = centres(boxes), centres(reference)
    ours = ours - np.median(ours - theirs, axis=0)
    distance = np.linalg.norm(ours[:, None] - theirs[None], axis=2)
    return bool((distance.argmin(axis=1) == np.arange(len(boxes))).all())


def extract_stain_cores(
    wsi_path: Path,
    stain_label: str,
    sample_id: str,
    he_rel_boxes: List[Dict[str, Any]],
    stain_out_dir: str,
    cfg: ExtractTMAConfig,
) -> List[Dict[str, Any]]:
    """Save every core of one stained slide.

    The H&E boxes are used for the H&E slide, with the semantic detector, and
    when ``per_stain_detection`` is off. Otherwise cores are detected on the
    slide itself, and kept if their number and arrangement agree with the H&E
    slide. If they disagree, ``fallback_to_he`` decides which boxes are used.
    ``detection_source`` in the result says what happened.

    Args:
        wsi_path (Path):
            Slide to cut.
        stain_label (str):
            ``"HnE"`` or the marker name.
        sample_id (str):
            Block the slide belongs to.
        he_rel_boxes (List[Dict[str, Any]]):
            Cores found by `get_reference_boxes`.
        stain_out_dir (str):
            Existing folder that receives the cores.
        cfg (ExtractTMAConfig):
            Settings.

    Returns:
        List[Dict[str, Any]]:
            One record per core; see
            `rocqipath.tools.extraction.engine.extract_boxes`.

    Raises:
        ExtractionError:
            If the folder holds the results of another slide.

    """
    boxes = he_rel_boxes
    source = "semantic_he_reference" if cfg.detector == "semantic" else "he_reference"
    if stain_label != "HnE" and cfg.detector == "otsu" and cfg.per_stain_detection:
        own = _detect_cores(wsi_path, cfg, enhance=cfg.ihc_enhance)
        if own and _same_layout(own, he_rel_boxes):
            boxes, source = own, "per_stain_otsu"
        else:
            logger.warning(
                f"{sample_id} | {stain_label}: its {len(own)} core(s) do not match the "
                f"{len(he_rel_boxes)} H&E core(s); using the "
                + ("H&E boxes" if cfg.fallback_to_he else "slide's own boxes, numbering may differ")
            )
            if cfg.fallback_to_he:
                source = "he_fallback"
            else:
                boxes, source = own, "per_stain_otsu" if own else "otsu_empty"
    config = {k: v for k, v in asdict(cfg).items() if k not in ("tif_tile", "tif_pyramid")}
    return extract_boxes(
        wsi_path,
        boxes,
        Path(stain_out_dir),
        cfg,
        slide_calibration(wsi_path, cfg.source_magnification),
        prefix="core",
        sample_id=sample_id,
        detection_source=source,
        box_scale=cfg.box_scale,
        extra_meta={"stain": stain_label, "config": config},
    )


def run_tma_extraction_pipeline(
    input_dir: str,
    output_root: str,
    cfg: Optional[ExtractTMAConfig] = None,
) -> Tuple[List[Path], List[Dict[str, str]]]:
    """Extract the cores of every TMA block in a folder.

    A block or slide that fails is logged and does not stop the others.

    Args:
        input_dir (str):
            Folder searched recursively for slides.
        output_root (str):
            Output root.
        cfg (ExtractTMAConfig, optional):
            Settings. Defaults to ``ExtractTMAConfig()``.

    Returns:
        tuple:
            ``(manifests, failed)``: the slide manifest of every extracted
            slide, and ``{"case_id", "reason"}`` for every block or slide that
            gave no cores.

    Raises:
        ImportError:
            If pyvips is not installed.
        ExtractionError:
            If the folder holds no usable slides, or every block failed.

    """
    require_pyvips()
    cfg = cfg or ExtractTMAConfig()
    layout = OutputLayout(output_root)
    module_dir = layout.module_dir("tissue_extraction")
    configure_logging(save_dir=str(module_dir), log_filename="tma_extraction.log")
    print_summary_table(
        [
            ("Input dir", input_dir),
            ("Output dir", str(module_dir)),
            ("Stains", ", ".join(cfg.stains)),
            ("Detection zoom", f"{cfg.detection_magnification:g}x"),
            ("Detector", cfg.detector),
            ("Output zoom", f"{cfg.target_magnification:g}x"),
            ("Min area fraction", f"{cfg.min_area_fraction:.4f}"),
            ("Circles only", str(cfg.only_circles)),
            ("Min circularity", f"{cfg.min_circularity:.2f}"),
            ("Box scale", f"{cfg.box_scale:.2f}"),
            ("Per-stain Otsu", str(cfg.per_stain_detection)),
            ("Fallback to H&E", str(cfg.fallback_to_he)),
            ("IHC enhance", str(cfg.ihc_enhance)),
            ("CLAHE clip", str(cfg.clahe_clip_limit) if cfg.ihc_enhance else "n/a"),
            ("CLAHE tile", str(cfg.clahe_tile_size) if cfg.ihc_enhance else "n/a"),
            ("TIF compression", cfg.tif_compression),
            ("Skip existing", str(cfg.skip_existing)),
        ],
        title="Core Extraction",
    )

    blocks, failed = discover_pairs(input_dir, cfg.stains)
    if not blocks and not failed:
        raise ExtractionError(f"No WSI files found in {input_dir}")

    def fail(case_id: str, reason: str) -> None:
        """Log a failure and add it to the result."""
        logger.error(f"{case_id}: {reason}")
        failed.append({"case_id": case_id, "reason": reason})

    everything = not cfg.stains or "all" in {stain.lower() for stain in cfg.stains}

    def wanted(label: str) -> bool:
        """Whether the user asked for this stain."""
        if everything:
            return True
        if label == "HnE":
            return any(_is_he(stain) for stain in cfg.stains)
        return any(re.fullmatch(stain_regex(s, separators=True), label, re.I) for s in cfg.stains)

    manifests: List[Path] = []
    for number, (sample_id, stains) in enumerate(blocks.items(), 1):
        logger.info(f"[{number}/{len(blocks)}] {sample_id}: {', '.join(stains)}")
        if "HnE" not in stains:
            fail(sample_id, f"no H&E slide (found {', '.join(stains)})")
            continue
        selected = {label: path for label, path in stains.items() if wanted(label)}
        if not selected:
            fail(sample_id, f"none of the stains {cfg.stains} (found {', '.join(stains)})")
            continue
        try:
            boxes, rejected = get_reference_boxes(stains["HnE"], cfg)
        except Exception as exc:
            logger.exception(f"{sample_id}: core detection failed")
            fail(sample_id, f"core detection failed: {exc}")
            continue
        if not boxes:
            fail(sample_id, "no cores found; lower min_area_fraction or min_circularity")
            if cfg.detector != "semantic":  # semantic manifests explain what was rejected
                continue

        for label, path in selected.items():
            out = layout.item_dir("tissue_extraction", path.stem)
            try:
                records = extract_stain_cores(path, label, sample_id, boxes, str(out), cfg)
                manifest = out / f"{sample_id}_{label}_manifest.json"
                write_slide_manifest(
                    manifest,
                    pipeline="core",
                    sample_id=sample_id,
                    source_file=path.name,
                    n_regions=len(records),
                    regions=records,
                    extra_meta={
                        "source_path": str(path.resolve()),
                        **(
                            {"rejected_regions": rejected, "n_rejected": len(rejected)}
                            if cfg.detector == "semantic"
                            else {}
                        ),
                    },
                )
            except Exception as exc:
                logger.exception(f"{sample_id} | {label} failed")
                fail(f"{sample_id}_{label}", str(exc))
                continue
            manifests.append(manifest)

    if not manifests:
        details = "; ".join(f"{entry['case_id']}: {entry['reason']}" for entry in failed)
        raise ExtractionError(f"TMA extraction gave no cores ({details})")
    logger.info(f"Core extraction complete: {len(manifests)} slide(s), {len(failed)} failed")
    return manifests, failed
