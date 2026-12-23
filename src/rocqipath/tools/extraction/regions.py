"""Extract the separate pieces of tissue from ordinary whole-slide images.

Use this for biopsies, resections and any slide with one or a few pieces of
tissue. For tissue microarrays, where round cores of several stains have to be
matched, use `rocqipath.tools.extraction.tma`.

How one slide is processed:

1. the magnification and pixel size are resolved
   (`rocqipath.io.slide.slide_calibration`);
2. tissue is found on a small copy of the slide at
   ``detection_magnification``, by Otsu threshold or with a TIAToolbox model;
3. every piece larger than ``min_area_fraction`` is cut from the full
   resolution slide and saved at ``target_magnification``
   (`rocqipath.tools.extraction.engine`).

Files go to ``<output_dir>/tissue_extraction/<slide>/``: for each region
``region_001.tif``, ``region_001_preview.jpg`` and
``region_001_manifest.json``, and one ``<slide>_manifest.json`` listing them.
Boxes are given as fractions of the slide and in level-0 pixels.

Most users call the workflow::

    import rocqipath as rp

    result = rp.extract_tissue("./data/wsi", "./data/extracted", target_magnification=20)

One slide can also be processed directly::

    from rocqipath.tools.extraction import ExtractTissueConfig, extract_tissue_regions

    regions = extract_tissue_regions("./slide_01.svs", "./out", ExtractTissueConfig())

"""

from __future__ import annotations

__all__ = [
    "ExtractTissueConfig",
    "extract_tissue_regions",
    "run_tissue_pipeline",
]

from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from rocqipath._internal.console import print_summary_table
from rocqipath._internal.logging import configure_logging, logger
from rocqipath.io.discovery import list_slides
from rocqipath.io.manifest import write_slide_manifest
from rocqipath.io.output import OutputLayout
from rocqipath.io.slide import slide_calibration
from rocqipath.tools.extraction.config import ExtractTissueConfig
from rocqipath.tools.extraction.engine import extract_boxes, require_pyvips
from rocqipath.tools.tissue.detection import _detect_regions, _load_thumbnail
from rocqipath.utils.exceptions import ExtractionError


def extract_tissue_regions(
    wsi_path: str,
    output_dir: str,
    cfg: Optional[ExtractTissueConfig] = None,
    *,
    item_magnification: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Detect and save all tissue regions of one slide.

    Args:
        wsi_path (str):
            Slide file.
        output_dir (str):
            Output root; files go to ``tissue_extraction/<slide>/`` below it.
        cfg (ExtractTissueConfig, optional):
            Settings. Defaults to ``ExtractTissueConfig()``.
        item_magnification (float, optional):
            Magnification recorded by the workflow that made the slide. Used
            only when neither the settings nor the slide know it.

    Returns:
        List[Dict[str, Any]]:
            One record per region in reading order, as returned by
            `rocqipath.tools.extraction.engine.extract_boxes`. Empty, with a
            logged warning, when no tissue was found.

    Raises:
        ImportError:
            If pyvips is not installed.
        FileNotFoundError:
            If ``wsi_path`` does not exist.
        ValueError:
            If the magnification of the slide is unknown, or lower than the
            output or detection magnification.
        ExtractionError:
            If the output folder holds the results of another slide.

    Examples:
        >>> extract_tissue_regions("slide_01.svs", "out")  # doctest: +SKIP

    """
    require_pyvips()
    path = Path(wsi_path)
    if not path.is_file():
        raise FileNotFoundError(f"WSI not found: {wsi_path}")
    cfg = cfg or ExtractTissueConfig()
    slide_name = path.stem
    slide_dir = OutputLayout(output_dir).item_dir("tissue_extraction", slide_name)
    calibration = slide_calibration(path, cfg.source_magnification, item_magnification)

    if cfg.detector == "semantic":
        from rocqipath.tools.tissue.semantic import semantic_regions

        known = cfg.replace(source_magnification=calibration.magnification)
        boxes, _rejected = semantic_regions(path, known)
    else:
        thumbnail = _load_thumbnail(path, cfg.detection_magnification, calibration.magnification)
        boxes = _detect_regions(thumbnail, cfg.min_area_fraction)
    if not boxes:
        logger.warning(
            f"{slide_name} | No tissue detected; try min_area_fraction < {cfg.min_area_fraction}"
        )

    records = extract_boxes(
        path,
        boxes,
        slide_dir,
        cfg,
        calibration,
        prefix="region",
        sample_id=slide_name,
        detection_source=cfg.detector,
    )
    write_slide_manifest(
        slide_dir / f"{slide_name}_manifest.json",
        pipeline="tissue",
        sample_id=slide_name,
        source_file=path.name,
        n_regions=len(records),
        regions=records,
    )
    return records


def run_tissue_pipeline(
    input_dir: Union[str, Path, Sequence[Union[str, Path]]],
    output_dir: str,
    cfg: Optional[ExtractTissueConfig] = None,
    *,
    item_magnifications: Optional[Mapping[Path, Optional[float]]] = None,
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Path]]:
    """Extract tissue regions from several slides.

    One slide that fails is logged and does not stop the others.

    Args:
        input_dir (str, pathlib.Path or sequence of paths):
            A folder of slides, or a list of slide files and folders. Folders
            are not searched recursively.
        output_dir (str):
            Output root.
        cfg (ExtractTissueConfig, optional):
            Settings. Defaults to ``ExtractTissueConfig()``.
        item_magnifications (Mapping[Path, float], optional):
            Magnification recorded for each slide by an earlier workflow.

    Returns:
        tuple:
            ``(regions, failed)``: region records by slide name (file name
            without extension), and the slide files that gave no result. A
            second slide with the same name counts as failed, because both
            would be written to the same folder.

    Raises:
        ImportError:
            If pyvips is not installed.
        ExtractionError:
            If there are no slides, or every slide failed.

    """
    require_pyvips()
    cfg = cfg or ExtractTissueConfig()
    sources = [input_dir] if isinstance(input_dir, (str, Path)) else list(input_dir)
    module_dir = OutputLayout(output_dir).module_dir("tissue_extraction")
    configure_logging(save_dir=str(module_dir), log_filename="tissue_extraction.log")
    print_summary_table(
        [
            ("Input", ", ".join(map(str, sources))),
            ("Output dir", str(module_dir)),
            ("Detection zoom", f"{cfg.detection_magnification:g}x"),
            ("Detector", cfg.detector),
            ("Output zoom", f"{cfg.target_magnification:g}x"),
            ("Min area fraction", f"{cfg.min_area_fraction:.4f}"),
            ("Preview scale", f"{cfg.preview_scale:.2f}"),
            ("TIF compression", cfg.tif_compression),
            ("TIF quality", str(cfg.tif_quality)),
            ("Skip existing", str(cfg.skip_existing)),
        ],
        title="Tissue Region Extraction",
    )

    slides = list_slides(sources)
    if not slides:
        raise ExtractionError(f"No WSI files found in {input_dir}")

    results: Dict[str, List[Dict[str, Any]]] = {}
    failed: Dict[Path, str] = {}
    for path in slides:
        logger.info(f"Processing: {path.name}")
        try:
            if path.stem in results:
                raise ExtractionError(
                    f"another slide in this run is also named {path.stem!r}. Rename one of them "
                    f"or extract {path} into another output folder"
                )
            results[path.stem] = extract_tissue_regions(
                str(path),
                output_dir,
                cfg,
                item_magnification=(item_magnifications or {}).get(path),
            )
            logger.info(f"{path.name}: {len(results[path.stem])} region(s)")
        except Exception as exc:
            logger.exception(f"{path.name} failed: {exc}")
            failed[path] = str(exc)
    if not results:
        details = "; ".join(f"{path.name}: {reason}" for path, reason in failed.items())
        raise ExtractionError(f"Tissue extraction failed for every slide ({details})")

    logger.info(f"Tissue pipeline complete: {len(results)}/{len(slides)} processed")
    return results, list(failed)
