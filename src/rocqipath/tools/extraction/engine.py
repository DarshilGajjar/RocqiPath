"""Cut detected boxes out of a slide: the step tissue and TMA extraction share.

Detection hands over boxes as fractions of the slide size, so they do not
depend on the magnification they were found at. For each box this module:

1. converts it to level-0 pixels, enlarges it if asked, and clips it at the
   slide edges (`absolute_box`);
2. keeps the existing images when they are identical (``skip_existing``);
3. crops level 0, resizes to the output magnification and stamps the true
   pixel size;
4. writes ``<tag>.tif``, ``<tag>_preview.jpg`` and ``<tag>_manifest.json``,
   where ``<tag>`` is ``region_001`` or ``core_001``.

The manifest is written last, so a file without a manifest was interrupted and
is written again by the next run. libvips streams the pixels: memory use does
not grow with the size of the region.

"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rocqipath._internal.logging import logger
from rocqipath.io.images import save_preview, save_tif
from rocqipath.io.manifest import region_is_current, write_region_manifest
from rocqipath.io.slide import SlideCalibration
from rocqipath.io.vips import apply_component_mask, flatten_white, resample_region
from rocqipath.utils.exceptions import ExtractionError

for _n in ("pyvips", "VIPS", "PIL", "PIL.Image", "PIL.TiffImagePlugin", "matplotlib", "openslide"):
    logging.getLogger(_n).setLevel(logging.CRITICAL)

_OUTPUT_SETTINGS = ("tif_tile", "tif_pyramid", "tif_compression", "tif_quality", "preview_scale")


def require_pyvips() -> None:
    """Check that libvips loads, before a batch starts.

    Raises:
        ImportError:
            If pyvips or the native libvips library is missing, with the
            install command.

    """
    try:
        import pyvips  # noqa: F401
    except (ImportError, OSError) as exc:
        raise ImportError("pyvips required. pip install rocqipath[extraction]") from exc


def absolute_box(
    box: Dict[str, float], slide_size: Tuple[int, int], scale: float = 1.0
) -> Dict[str, int]:
    """Convert a relative box to level-0 pixels.

    Args:
        box (Dict[str, float]):
            ``rx``, ``ry`` (top-left corner), ``rw`` and ``rh`` as fractions of
            the slide size.
        slide_size (Tuple[int, int]):
            Level-0 ``(width, height)``.
        scale (float):
            Enlarges the box around its centre before clipping. ``1.0`` keeps
            it.

    Returns:
        Dict[str, int]:
            ``x``, ``y``, ``w`` and ``h``. Parts outside the slide are cut off,
            so a box at the edge becomes smaller and is not moved.

    Examples:
        >>> absolute_box({"rx": 0.0, "ry": 0.5, "rw": 0.2, "rh": 0.2}, (100, 100), scale=1.5)
        {'x': 0, 'y': 45, 'w': 25, 'h': 30}

    """
    out = {}
    for axis, size, start, length in (("x", "w", "rx", "rw"), ("y", "h", "ry", "rh")):
        full = slide_size[0] if axis == "x" else slide_size[1]
        low, extent = int(box[start] * full), int(box[length] * full)
        if scale != 1.0:
            centre, extent = low + extent // 2, int(extent * scale)
            low = centre - extent // 2
        high = min(full, low + extent)
        low = max(0, min(low, full - 1))
        out[axis], out[size] = low, max(1, high - low)
    return {key: out[key] for key in ("x", "y", "w", "h")}


def _refuse_foreign_folder(out_dir: Path, prefix: str, wsi_path: Path) -> None:
    """Stop before overwriting the results of another slide with the same name.

    Args:
        out_dir (Path):
            Output folder of the slide.
        prefix (str):
            ``"region"`` or ``"core"``.
        wsi_path (Path):
            Slide about to be extracted.

    Raises:
        ExtractionError:
            If the folder holds regions of a different slide file that still
            exists.

    """
    try:
        manifest = json.loads((out_dir / f"{prefix}_001_manifest.json").read_text(encoding="utf-8"))
        owner = Path(manifest["source_path"])
    except (OSError, ValueError, KeyError, TypeError):
        return
    if owner.exists() and not owner.samefile(wsi_path):
        raise ExtractionError(
            f"{out_dir} already holds the results of {owner}, a different slide with the same "
            f"name as {wsi_path}. Rename one of them or use another output folder"
        )


def extract_boxes(
    wsi_path: Path,
    boxes: List[Dict[str, Any]],
    out_dir: Path,
    cfg: Any,
    calibration: SlideCalibration,
    *,
    prefix: str,
    sample_id: str,
    detection_source: str,
    box_scale: float = 1.0,
    extra_meta: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Save every box of one slide as an image with a preview and a manifest.

    An existing image is kept only when ``cfg.skip_existing`` is set and its
    manifest shows the same unmodified slide file, box, mask, magnification,
    pixel size and TIFF settings. Otherwise it is written again. The manifest
    always describes the current run.

    When a box carries a ``_component_mask`` (semantic tissue detection),
    everything outside that piece of tissue is painted white.

    Args:
        wsi_path (Path):
            Slide to cut.
        boxes (List[Dict[str, Any]]):
            Relative boxes from a detector. Extra numeric keys are recorded as
            shape metrics.
        out_dir (Path):
            Existing folder that receives the files.
        cfg (Any):
            Extraction config: output magnification, TIFF settings,
            ``preview_scale`` and ``skip_existing``.
        calibration (SlideCalibration):
            Scale of the slide, from `rocqipath.io.slide.slide_calibration`.
        prefix (str):
            ``"region"`` or ``"core"``; starts the file names and names the
            number and tag keys of the records.
        sample_id (str):
            Sample written into the manifests.
        detection_source (str):
            How the boxes were found.
        box_scale (float):
            Enlargement passed to `absolute_box`.
        extra_meta (Dict[str, Any], optional):
            Further manifest entries.

    Returns:
        List[Dict[str, Any]]:
            One record per box: ``<prefix>_number``, ``<prefix>_tag``,
            ``detection_source``, ``relative_box``, ``absolute_box`` (level-0
            pixels), ``status`` (``"saved"`` or ``"skipped_existing"``) and
            ``shape_metrics`` when the detector measured them.

    Raises:
        ExtractionError:
            If the folder holds the results of another slide.

    """
    import pyvips

    _refuse_foreign_folder(out_dir, prefix, wsi_path)
    slide = flatten_white(pyvips.Image.new_from_file(str(wsi_path)))
    scale = calibration.magnification / cfg.target_magnification
    records: List[Dict[str, Any]] = []

    for number, box in enumerate(boxes, 1):
        tag = f"{prefix}_{number:03d}"
        rel_box = {key: box[key] for key in ("rx", "ry", "rw", "rh")}
        abs_box = absolute_box(rel_box, (slide.width, slide.height), box_scale)
        component_mask = box.get("_component_mask")
        metrics = {
            key: value
            for key, value in box.items()
            if key not in rel_box and key not in ("_component_mask", "polygon_relative")
        }
        # Everything that changes the pixels; compared before a file is kept.
        content = {
            "source_path": str(wsi_path.resolve()),
            "source_mtime_ns": wsi_path.stat().st_mtime_ns,
            "coordinates": {"relative": rel_box, "absolute_pixels": abs_box},
            "source_magnification": calibration.magnification,
            "output_magnification": cfg.target_magnification,
            "mpp_x": calibration.mpp_x * scale,
            "mpp_y": calibration.mpp_y * scale,
            "mpp_source": calibration.mpp_source,
            "output_settings": {name: getattr(cfg, name) for name in _OUTPUT_SETTINGS},
            # None without a mask, so that a masked file is not taken for a whole one
            "background_outside_polygon": None if component_mask is None else "white",
            "polygon_relative": None if component_mask is None else box["polygon_relative"],
        }
        manifest_path = out_dir / f"{tag}_manifest.json"
        if cfg.skip_existing and region_is_current(out_dir, tag, content):
            status = "skipped_existing"
        else:
            manifest_path.unlink(missing_ok=True)  # an interrupted write must not look finished
            region = resample_region(
                slide.crop(*abs_box.values()),
                source_magnification=calibration.magnification,
                target_magnification=cfg.target_magnification,
                mpp_x=calibration.mpp_x,
                mpp_y=calibration.mpp_y,
            )
            if component_mask is not None:
                region = apply_component_mask(region, component_mask)
            save_tif(region, out_dir / f"{tag}.tif", cfg)
            save_preview(region, out_dir / f"{tag}_preview.jpg", cfg.preview_scale)
            status = "saved"
        write_region_manifest(
            manifest_path,
            pipeline="tissue" if prefix == "region" else prefix,
            sample_id=sample_id,
            region_number=number,
            source_file=wsi_path.name,
            rel_box=rel_box,
            abs_box=abs_box,
            full_slide_dims={"width": slide.width, "height": slide.height},
            detection_source=detection_source,
            extra_meta={
                **content,
                "magnification_source": calibration.magnification_source,
                **({"shape_metrics": metrics} if metrics else {}),
                **(extra_meta or {}),
            },
        )
        logger.info(f"  {status:<16} {wsi_path.stem}/{tag}  [{detection_source}]")
        records.append(
            {
                f"{prefix}_number": number,
                f"{prefix}_tag": tag,
                "detection_source": detection_source,
                "relative_box": rel_box,
                "absolute_box": abs_box,
                **({"shape_metrics": metrics} if metrics else {}),
                "status": status,
            }
        )

    current = {record[f"{prefix}_tag"] for record in records}
    old = sorted(p.stem for p in out_dir.glob(f"{prefix}_*.tif") if p.stem not in current)
    if old:
        logger.warning(
            f"{out_dir} still holds {', '.join(old)} from an earlier run with other settings; "
            "they are not part of this result. Delete them if you no longer need them"
        )
    return records
