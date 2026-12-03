"""Extract contiguous tissue regions from ordinary whole-slide images.

For slides with multiple discrete tissue regions (e.g. microarrays or
biopsy punch collections), use `rocqipath.extraction.tma`
instead. This module handles regular biopsies, resections, and any slide
containing a single contiguous tissue section.

The config is intentionally simple — no circularity filter,
no per-stain registration, no IHC enhancement.

Quickstart
----------
Most users call the workflow::

    import rocqipath as rp

    result = rp.extract_tissue("./data/wsi", "./data/extracted", detection_magnification=1.25)

This module is its engine. One slide can also be processed directly::

    from rocqipath.extraction import ExtractTissueConfig, extract_tissue_regions

    regions = extract_tissue_regions("./slide_01.svs", "./out", ExtractTissueConfig())
"""

from __future__ import annotations

__all__ = [
    "ExtractTissueConfig",
    "extract_tissue_regions",
    "run_tissue_pipeline",
]

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union
from rocqipath.extraction.config import ExtractTissueConfig
from rocqipath.tissue.detection import _detect_regions, _load_thumbnail
from rocqipath.extraction.engine import (
    SUPPORTED_EXTENSIONS,
    _resolve_vips_magnification,
)
from rocqipath._internal.logging import configure_logging, get_logger, logger
from rocqipath.io.output import OutputLayout
from rocqipath.io.images import save_preview as _save_preview
from rocqipath.io.images import save_tif as _save_tif
from rocqipath.io.manifest import region_outputs_exist as _region_outputs_exist
from rocqipath.io.manifest import write_region_manifest as _write_region_manifest
from rocqipath.io.manifest import write_slide_manifest as _write_slide_manifest
from rocqipath._internal.config_panel import print_config_panel
from rocqipath.io.vips import apply_component_mask as _apply_component_mask
from rocqipath.io.vips import resample_region as _resample_region

try:
    import pyvips

    _PYVIPS_AVAILABLE = True
except (ImportError, OSError):
    pyvips = None
    _PYVIPS_AVAILABLE = False  # type: ignore[assignment]

_log = get_logger("tissue_extraction")

# ══════════════════════════════════════════════════════════════════════════════
# Plain-text configuration summary
# ══════════════════════════════════════════════════════════════════════════════


def _print_config_panel(cfg: ExtractTissueConfig, input_dir: str, output_dir: str) -> None:
    """Print the resolved run configuration.

    Printed once at the start of `run_tissue_pipeline` so the
    operator can see exactly which parameters will be used before
    processing begins.

    Parameters
    ----------
    cfg : ExtractTissueConfig
        The configuration whose fields are displayed.
    input_dir : str
        Input directory path, shown as the first row (not part of
        ``cfg`` since it's a pipeline argument rather than a config
        field).
    output_dir : str
        Output directory path, shown as the second row.

    Notes
    -----
    Purely a display/logging side effect — writes to
    plain text and returns
    nothing.
    """
    print_config_panel(
        title="Tissue Region Extraction",
        rows=[
            ("Input dir", input_dir),
            ("Output dir", output_dir),
            ("Detection zoom", f"{cfg.detection_magnification:g}x"),
            ("Detector", cfg.detector),
            ("Output zoom", f"{cfg.target_magnification:g}x"),
            ("Min area fraction", f"{cfg.min_area_fraction:.4f}"),
            ("Preview scale", f"{cfg.preview_scale:.2f}"),
            ("TIF compression", cfg.tif_compression),
            ("TIF quality", str(cfg.tif_quality)),
            ("Skip existing", str(cfg.skip_existing)),
        ],
    )


def _is_masked_output(manifest_path: Path) -> bool:
    """Whether an existing region was saved with its background whitened.

    Stops ``skip_existing`` from keeping rectangular semantic crops written
    before component masking existed.
    """
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and manifest.get("background_outside_polygon") == "white"


# ══════════════════════════════════════════════════════════════════════════════
# Single-slide extraction
# ══════════════════════════════════════════════════════════════════════════════


def extract_tissue_regions(
    wsi_path: str,
    output_dir: str,
    cfg: Optional[ExtractTissueConfig] = None,
) -> List[Dict[str, Any]]:
    """Detect and extract all tissue regions from a single whole-slide image.

    Parameters
    ----------
    wsi_path : str
    output_dir : str
        A subdirectory named after the slide stem is created inside it.
    cfg : ExtractTissueConfig or None

    Returns
    -------
    list[dict]
        One dict per region with keys region_number, region_tag,
        relative_box, absolute_box, status.

    Raises
    ------
    FileNotFoundError  when wsi_path does not exist
    ImportError        when pyvips is not installed
    """
    if not _PYVIPS_AVAILABLE:
        raise ImportError("pyvips required. pip install rocqipath[extraction]")
    if not Path(wsi_path).is_file():
        raise FileNotFoundError(f"WSI not found: {wsi_path}")
    if cfg is None:
        cfg = ExtractTissueConfig()

    slide_name = Path(wsi_path).stem
    slide_dir = OutputLayout(output_dir).item_dir("tissue_extraction", slide_name)

    if cfg.detector == "semantic":
        from rocqipath.tissue.semantic import semantic_regions

        rel_boxes, _rejected = semantic_regions(Path(wsi_path), cfg)
        detection_source = "semantic"
    else:
        thumbnail = _load_thumbnail(
            Path(wsi_path),
            target_magnification=cfg.detection_magnification,
            source_magnification=cfg.source_magnification,
        )
        rel_boxes = _detect_regions(
            thumbnail, cfg.min_area_fraction, only_circles=False, min_circularity=0.0
        )
        detection_source = "otsu"

    if not rel_boxes:
        logger.warning(
            f"{slide_name} | No regions detected — try min_area_fraction < {cfg.min_area_fraction}"
        )
        _write_slide_manifest(
            slide_dir / f"{slide_name}_manifest.json",
            pipeline="tissue",
            sample_id=slide_name,
            source_file=Path(wsi_path).name,
            n_regions=0,
            regions=[],
        )
        return []

    logger.info(f"{slide_name} | {len(rel_boxes)} region(s) detected")

    full_img = pyvips.Image.new_from_file(str(wsi_path))
    full_w, full_h = full_img.width, full_img.height
    full_dims = {"width": full_w, "height": full_h}
    source_mag, mag_source = _resolve_vips_magnification(full_img, cfg.source_magnification)

    manifests: List[Dict[str, Any]] = []

    for idx, box in enumerate(rel_boxes):
        n = idx + 1
        tag = f"region_{n:03d}"
        rdir = slide_dir

        rel_box = {key: box[key] for key in ("rx", "ry", "rw", "rh")}
        component_mask = box.get("_component_mask")
        polygon_relative = box.get("polygon_relative")
        shape_metrics = {
            key: value
            for key, value in box.items()
            if key not in rel_box and not key.startswith("_") and key != "polygon_relative"
        }
        x = int(rel_box["rx"] * full_w)
        y = int(rel_box["ry"] * full_h)
        w = int(rel_box["rw"] * full_w)
        h = int(rel_box["rh"] * full_h)
        x = max(0, min(x, full_w - 1))
        y = max(0, min(y, full_h - 1))
        w = max(1, min(w, full_w - x))
        h = max(1, min(h, full_h - y))
        abs_box: Dict[str, int] = {"x": x, "y": y, "w": w, "h": h}

        if (
            cfg.skip_existing
            and _region_outputs_exist(rdir, tag)
            and (component_mask is None or _is_masked_output(rdir / f"{tag}_manifest.json"))
        ):
            logger.info(f"  SKIPPED  {tag}")
            status = "skipped_existing"
        else:
            region = _resample_region(
                full_img.crop(x, y, w, h),
                source_magnification=source_mag,
                target_magnification=cfg.target_magnification,
            )
            if component_mask is not None:
                region = _apply_component_mask(region, component_mask)
            _save_tif(region, rdir / f"{tag}.tif", cfg)
            _save_preview(region, rdir / f"{tag}_preview.jpg", cfg.preview_scale)
            _write_region_manifest(
                rdir / f"{tag}_manifest.json",
                pipeline="tissue",
                sample_id=slide_name,
                region_number=n,
                source_file=Path(wsi_path).name,
                rel_box=rel_box,
                abs_box=abs_box,
                full_slide_dims=full_dims,
                detection_source=detection_source,
                extra_meta={
                    "source_magnification": source_mag,
                    "magnification_source": mag_source,
                    "output_magnification": cfg.target_magnification,
                    **(
                        {"background_outside_polygon": "white"}
                        if component_mask is not None
                        else {}
                    ),
                    **({"polygon_relative": polygon_relative} if polygon_relative else {}),
                    **({"shape_metrics": shape_metrics} if shape_metrics else {}),
                },
            )
            logger.info(f"  SAVED    {tag}")
            status = "saved"

        manifests.append(
            {
                "region_number": n,
                "region_tag": tag,
                "relative_box": rel_box,
                "absolute_box": abs_box,
                "status": status,
            }
        )

    _write_slide_manifest(
        slide_dir / f"{slide_name}_manifest.json",
        pipeline="tissue",
        sample_id=slide_name,
        source_file=Path(wsi_path).name,
        n_regions=len(manifests),
        regions=manifests,
    )
    return manifests


# ══════════════════════════════════════════════════════════════════════════════
# Batch entry point
# ══════════════════════════════════════════════════════════════════════════════


def run_tissue_pipeline(
    input_dir: Union[str, Path, Sequence[Union[str, Path]]],
    output_dir: str,
    cfg: Optional[ExtractTissueConfig] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Detect and extract tissue regions from whole-slide images.

    Parameters
    ----------
    input_dir : str, pathlib.Path or sequence of paths
        A folder whose supported slides are processed, or a list of slide
        files and folders.
    output_dir : str
    cfg : ExtractTissueConfig or None

    Returns
    -------
    dict  { slide_stem: [region_manifest, ...] }
    """
    if not _PYVIPS_AVAILABLE:
        raise ImportError("pyvips required. pip install rocqipath[extraction]")
    if cfg is None:
        cfg = ExtractTissueConfig()

    sources = [input_dir] if isinstance(input_dir, (str, Path)) else list(input_dir)
    module_dir = OutputLayout(output_dir).module_dir("tissue_extraction")
    configure_logging(save_dir=str(module_dir), log_filename="tissue_extraction.log")
    _print_config_panel(cfg, ", ".join(map(str, sources)), str(module_dir))

    wsi_files = []
    for source in map(Path, sources):
        if source.is_dir():
            wsi_files.extend(
                sorted(
                    p
                    for p in source.iterdir()
                    if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
                )
            )
        else:
            wsi_files.append(source)
    if not wsi_files:
        logger.warning(f"No WSI files found in {input_dir}")
        return {}

    logger.info(f"Tissue pipeline — {len(wsi_files)} slide(s)")
    results: Dict[str, List[Dict[str, Any]]] = {}

    for wsi_path in wsi_files:
        logger.info(f"Processing: {wsi_path.name}")
        try:
            regions = extract_tissue_regions(str(wsi_path), output_dir, cfg)
            results[wsi_path.stem] = regions
            logger.info(f"{wsi_path.name} — {len(regions)} region(s)")
        except Exception as exc:
            logger.exception(f"{wsi_path.name} failed: {exc}")

    logger.info(f"Tissue pipeline complete — {len(results)}/{len(wsi_files)} processed")
    return results
