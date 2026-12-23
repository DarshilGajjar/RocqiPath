"""Every workflow RocqiPath can run, in one place.

Each function here follows the same pattern::

    result = rp.<workflow>(inputs, output_dir, *, config=None, **settings)

``inputs`` names what to process (files or folders), ``output_dir`` is where
results go, and ``settings`` are fields of the workflow's config class, given
either as keywords or as a complete ``config=`` object. The return value is a
`rocqipath.registry.Result` listing every file produced.

Heavy dependencies (OpenCV, libvips, OpenSlide, TIAToolbox, VALIS) are
imported inside the functions, so importing this module is cheap and
`rocqipath.list_workflows` works without any extras installed.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from rocqipath.tools.registration.config import AlignConfig
from rocqipath.analysis.ihc.config import QuantifyIHCConfig
from rocqipath.tools.extraction.config import ExtractPatchesConfig, ExtractTissueConfig, ExtractTMAConfig
from rocqipath.registry import InputSpec, Item, Result, workflow
from rocqipath.tools.stain.config import StainConfig
from rocqipath.visualization.config import CompareConfig, OverlayConfig

PathLike = Union[str, Path]
Outputs = Tuple[List[Item], Dict[str, Any]]


def _paths(inputs: Sequence[Item]) -> List[Path]:
    """Return the file or folder behind each input item."""
    return [Path(item.path) for item in inputs]


def _one_folder(inputs: Sequence[Item], workflow_name: str) -> Path:
    """Return the single input folder a folder-based workflow expects.

    Args:
        inputs (Sequence[Item]):
            Resolved inputs.
        workflow_name (str):
            Name shown in the error.

    Returns:
        Path:
            The folder.

    Raises:
        ValueError:
            If there is not exactly one input, or it is not a folder.

    """
    paths = _paths(inputs)
    if len(paths) != 1 or not paths[0].is_dir():
        raise ValueError(f"{workflow_name} expects one input folder; got {[str(p) for p in paths]}")
    return paths[0]


def _matching_stains(inputs: Sequence[Item], stains: Sequence[str]) -> List[Item]:
    """Keep the items of the requested stains.

    Args:
        inputs (Sequence[Item]):
            Resolved inputs.
        stains (Sequence[str]):
            Stain names in any letter case; ``"all"`` keeps everything.

    Returns:
        List[Item]:
            Items with a requested stain, and items without a recorded stain.

    """
    wanted = {stain.lower() for stain in stains}
    if "all" in wanted:
        return list(inputs)
    return [item for item in inputs if "stain" not in item.meta or str(item.meta["stain"]).lower() in wanted]


# ── Extraction ──────────────────────────────────────────────────────────────


@workflow(
    "extract_tissue",
    config=ExtractTissueConfig,
    extra="extraction",
    inputs=InputSpec(kind="whole-slide images or folders of them", roles=("aligned",)),
)
def extract_tissue(inputs: List[Item], output_dir: Path, *, config: ExtractTissueConfig) -> Outputs:
    """Cut each separate piece of tissue out of whole-slide images.

    Tissue is detected on a low-magnification thumbnail (Otsu thresholding
    by default, or a TIAToolbox model with ``detector="semantic"``). Each
    region is saved at ``target_magnification`` as a pyramidal TIFF with its
    true pixel size, a JPEG preview and a JSON manifest recording its position
    on the slide. Areas the scanner skipped are white.

    The magnification of a slide is taken from ``source_magnification`` when
    set, then the slide metadata, then the manifest beside a slide made by
    RocqiPath, then the input item.

    Args:
        inputs (path, list of paths, or Result):
            Slide files and/or folders of slides (any extension in
            `rocqipath.io.discovery.WSI_EXTENSIONS`), or an earlier result
            (e.g. from `align`) whose ``"aligned"`` slides are used. Folders
            are not searched recursively. Slides need different names.
        output_dir (path):
            Results go to ``<output_dir>/tissue_extraction/<slide>/``.
        config (ExtractTissueConfig, optional):
            Complete settings. Individual fields may instead be given as
            keywords, e.g. ``target_magnification=10``.

    Returns:
        Result:
            One ``"region"`` item per saved or already-existing region, with its
            box in ``meta``. ``summary["regions"]`` maps each slide name to its
            region records, and ``summary["failed"]`` lists the files that gave
            no result.

    Raises:
        ExtractionError:
            If there are no slides, or every slide failed.

    Examples:
        >>> import rocqipath as rp
        >>> result = rp.extract_tissue("slides/", "results/", target_magnification=10)  # doctest: +SKIP
        >>> [item.path.name for item in result.by_role("region")]  # doctest: +SKIP
        ['region_001.tif', 'region_002.tif']

    """
    from rocqipath.io.discovery import list_slides
    from rocqipath.io.output import safe_name
    from rocqipath.tools.extraction.regions import run_tissue_pipeline

    paths = _paths(inputs)
    regions, failed = run_tissue_pipeline(
        paths,
        str(output_dir),
        config,
        item_magnifications={Path(item.path): item.magnification for item in inputs},
    )
    sources = {p.stem: p for p in list_slides(paths) if p not in failed}
    items = []
    for slide, records in regions.items():
        for record in records:
            items.append(
                Item(
                    sample_id=slide,
                    role="region",
                    path=output_dir / "tissue_extraction" / safe_name(slide) / f"{record['region_tag']}.tif",
                    magnification=config.target_magnification,
                    source=sources[slide],
                    meta={k: v for k, v in record.items() if k != "region_tag"},
                )
            )
    return items, {"regions": regions, "failed": [path.name for path in failed]}


@workflow(
    "extract_tma",
    config=ExtractTMAConfig,
    extra="extraction",
    inputs=InputSpec(kind="a folder of H&E and IHC TMA slides"),
)
def extract_tma(inputs: List[Item], output_dir: Path, *, config: ExtractTMAConfig) -> Outputs:
    """Cut tissue-microarray cores out of H&E slides and their matching IHC slides.

    Slides are grouped into blocks by the sample ID in their filenames and
    classified as H&E or a marker by keyword (``HE``, ``CD8``, ...). Cores
    are detected on the H&E slide and on each IHC slide of the block. Where
    both agree, core *n* of every stain is the same core; where they do not,
    the H&E boxes are cut from the IHC slide (see ``fallback_to_he``).

    Args:
        inputs (path or list of paths):
            Folders searched recursively for TMA slides (any extension in
            `rocqipath.io.discovery.WSI_EXTENSIONS`).
        output_dir (path):
            Cores go to ``<output_dir>/tissue_extraction/<slide>/core_NNN.tif``.
        config (ExtractTMAConfig, optional):
            Complete settings, or give fields as keywords (``stains=["HE", "CD8"]``).

    Returns:
        Result:
            One ``"core"`` item per saved core. ``summary["slides"]`` maps each
            slide folder to its number of cores. ``summary["failed"]`` lists
            every block or slide without cores as ``{"case_id", "reason"}``:
            no H&E slide, no cores found, unknown stain, unreadable file.

    Raises:
        ValueError:
            If an input is not a folder.
        ExtractionError:
            If a folder holds no usable slides, or none of its blocks gave
            cores.

    Examples:
        >>> import rocqipath as rp
        >>> rp.extract_tma("tma_slides/", "results/", source_magnification=40)  # doctest: +SKIP

    """
    from rocqipath.tools.extraction.tma import run_tma_extraction_pipeline

    manifests: List[Path] = []
    failed: List[Dict[str, str]] = []
    for item in inputs:
        written, problems = run_tma_extraction_pipeline(
            str(_one_folder([item], "extract_tma")), str(output_dir), config
        )
        manifests += written
        failed += problems
    items: List[Item] = []
    slides: Dict[str, int] = {}
    for manifest_path in sorted(manifests):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        slide = manifest_path.parent.name
        slides[slide] = len(manifest["regions"])
        for region in manifest["regions"]:
            items.append(
                Item(
                    sample_id=manifest["sample_id"],
                    role="core",
                    path=manifest_path.with_name(f"{region['core_tag']}.tif"),
                    magnification=config.target_magnification,
                    source=Path(manifest["source_path"]),
                    meta={"slide": slide, "source_file": manifest["source_file"], **region},
                )
            )
    return items, {"slides": slides, "failed": failed}


@workflow(
    "extract_patches",
    config=ExtractPatchesConfig,
    extra="extraction",
    inputs=InputSpec(
        kind="the output of rp.align, or a folder of aligned slides (with reference=)",
        roles=("aligned", "reference"),
    ),
)
def extract_patches(
    inputs: List[Item],
    output_dir: Path,
    *,
    config: ExtractPatchesConfig,
    reference: Optional[PathLike] = None,
) -> Outputs:
    """Save matching patch pairs from reference slides and their aligned counterparts.

    A sliding window walks each reference slide at ``target_magnification``;
    wherever the reference patch holds at least ``tissue_threshold`` tissue,
    the same window is saved from the aligned slide as well, giving
    pixel-matched training or analysis pairs. A metadata JSON per case
    records every patch position so slides can be rebuilt later.

    Args:
        inputs (Result, output folder, or path):
            The result (or output folder) of `align`: each aligned slide
            is paired with the reference slide it was aligned to. Alternatively
            a folder of aligned slides laid out as
            ``<biomarker>/<sample>_<reference_name>/*.ome.tiff``, together
            with ``reference=``.
        output_dir (path):
            Pairs go to ``<output_dir>/patch_extraction/<sample>_<biomarker>/``.
        reference (path, optional):
            Only for a plain aligned folder: folder searched recursively for
            reference slides whose names match ``reference_pattern``.
        config (ExtractPatchesConfig, optional):
            Complete settings, or give fields as keywords (``patch_size=256``).

    Returns:
        Result:
            One ``"patch"`` item per saved patch image; ``meta`` holds its
            ``stain``, ``patch_id``, ``case_id`` and ``coordinates``.
            ``summary`` has ``processed``, ``skipped`` and ``failed`` counts and
            per-case ``cases``.

    Raises:
        TypeError:
            If a plain folder is given without ``reference``.
        ExtractionError:
            If no pair of slides was extracted.

    Examples:
        >>> import rocqipath as rp
        >>> aligned = rp.align("pairs/", "results/")  # doctest: +SKIP
        >>> pairs = rp.extract_patches(aligned, "results/", patch_size=512)  # doctest: +SKIP

    """
    from rocqipath.io.output import safe_name
    from rocqipath.tools.extraction.patches import extract_case_patches, run_patch_extraction

    references: dict = {}
    for item in inputs:
        if item.role == "reference":
            references.setdefault(item.meta.get("case_id"), item)
    aligned_items = [item for item in inputs if item.role == "aligned"]
    if aligned_items:
        wanted = {name.lower() for name in config.biomarker_folders}
        cases, left_out, used = [], [], {}
        for item in aligned_items:
            pair = str(item.meta.get("pair", "aligned"))
            if wanted and pair.lower() not in wanted:
                continue
            case_id = f"{item.sample_id}_{pair}"
            reference_item = references.get(item.meta.get("case_id"))
            if reference_item is None:
                left_out.append(
                    {"case_id": case_id, "status": "skipped", "reason": "no reference slide recorded"}
                )
            elif safe_name(case_id) in used:
                reason = (
                    f"{item.path} has the same case ID as {used[safe_name(case_id)]}, which was used; "
                    "extract it into another output folder"
                )
                left_out.append({"case_id": case_id, "status": "failed", "reason": reason})
            else:
                used[safe_name(case_id)] = item.path
                cases.append((case_id, str(reference_item.path), str(item.path)))
        summary = extract_case_patches(cases, str(output_dir), config, left_out)
    else:
        if reference is None:
            raise TypeError(
                "extract_patches() needs the output of rp.align, or reference= "
                "(the folder of reference slides) with a folder of aligned slides"
            )
        aligned = _one_folder(inputs, "extract_patches")
        summary = run_patch_extraction(str(reference), str(aligned), str(output_dir), config)
    items: List[Item] = []
    for case in summary["cases"]:
        if case.get("status") != "processed":
            continue
        case_dir = output_dir / "patch_extraction" / safe_name(case["case_id"])
        metadata = json.loads(
            (case_dir / f"{case['case_id']}_metadata.json").read_text(encoding="utf-8")
        )
        sample_id = case["case_id"].rsplit("_", 1)[0]
        for patch in metadata.get("patches", []):
            for key, value in sorted(patch.items()):
                if key.endswith("_path"):
                    items.append(
                        Item(
                            sample_id=sample_id,
                            role="patch",
                            path=Path(value),
                            magnification=config.target_magnification,
                            meta={
                                "stain": key[: -len("_path")],
                                "patch_id": patch.get("id"),
                                "case_id": case["case_id"],
                                "coordinates": patch.get("coordinates"),
                            },
                        )
                    )
    return items, summary


# ── Alignment ───────────────────────────────────────────────────────────────


@workflow(
    "align",
    config=AlignConfig,
    extra="valis",
    inputs=InputSpec(kind="a folder of pair folders, or two slides: reference then moving"),
)
def align(inputs: List[Item], output_dir: Path, *, config: AlignConfig) -> Outputs:
    """Register moving slides (e.g. IHC) onto reference slides (e.g. H&E).

    Pairs are discovered in pair folders such as ``cd8/he/`` and ``cd8/cd8/``
    and matched by the sample ID in their filenames. Each moving slide is
    registered with VALIS (rigid plus non-rigid, the default), or
    TIAToolbox (``backend="tia"``), optionally rigid only (``transforms="rigid"``), and
    exported as a pyramidal OME-TIFF on the reference slide's pixel grid,
    with a manifest recording its magnification, pixel size and registration
    quality. Optional QC figures show the aligned centers.

    A badly aligned slide is still exported so it can be inspected. Look at
    ``summary["low_quality"]`` before using the results: it names the pairs
    whose score missed the threshold. Pairs with ``quality_ok`` ``None`` were
    not judged, which is normal for VALIS unless
    ``valis__max_acceptable_error_um`` is set.

    Args:
        inputs (path or [reference, moving]):
            Folder containing the pair folders, or two slide files to align
            directly (reference first).
        output_dir (path):
            Aligned slides go to ``<output_dir>/alignment/<sample>_<moving>/``.
        config (AlignConfig, optional):
            Complete settings, or give fields as keywords. Backend settings
            are nested: ``valis__max_acceptable_error_um=100``,
            ``tia__device="cpu"``.

    Returns:
        Result:
            For every registered pair, an ``"aligned"`` item (the exported
            slide) and a ``"reference"`` item (the untouched reference slide it
            matches), plus ``"figure"`` items for QC images.
            ``summary["cases"]`` lists each pair with its paths. Its entries
            and the aligned item's ``meta`` hold ``quality_score``,
            ``quality_metric`` (``"ncc"``, higher is better, or
            ``"error_um"``, lower is better), ``quality_threshold`` and
            ``quality_ok``. ``summary["low_quality"]`` lists the case IDs with
            ``quality_ok`` ``False``, and ``summary["failed"]`` the pairs that
            produced no slide, with the reason.

    Raises:
        ExtractionError:
            If every pair of a folder failed.
        ImportError:
            If the chosen backend is not installed (two-slide input).
        RuntimeError:
            If the two given slides cannot be registered, or their VALIS error
            exceeds ``valis__max_acceptable_error_um``.

    Examples:
        >>> import rocqipath as rp
        >>> result = rp.align("pairs/", "results/", reference_name="he", moving_name="cd8")  # doctest: +SKIP
        >>> result.by_role("aligned")[0].path.name  # doctest: +SKIP
        'case01_cd8_aligned_moving.ome.tiff'

    """
    from rocqipath._internal.console import print_banner
    from rocqipath.tools.registration.pipeline import AlignmentProcessor, align_pair

    paths = _paths(inputs)
    failed: List[Dict[str, str]] = []
    if len(paths) == 2 and all(path.is_file() for path in paths):
        results = [align_pair(paths[0], paths[1], output_dir, config)]
    else:
        print_banner()
        processor = AlignmentProcessor(str(_one_folder(inputs, "align")), str(output_dir), config)
        results = processor.run()
        failed = processor.failed
    items: List[Item] = []
    cases = []
    for aligned in results:
        case = aligned.case
        if not aligned.aligned_moving_path:
            continue
        common = {"pair": case.pair_name, "case_id": case.case_id}
        items.append(
            Item(
                sample_id=case.sample_id,
                role="reference",
                path=Path(case.reference_file),
                meta=common,
            )
        )
        aligned_path = Path(aligned.aligned_moving_path)
        items.append(
            Item(
                sample_id=case.sample_id,
                role="aligned",
                path=aligned_path,
                magnification=aligned.magnification,
                source=Path(case.moving_file),
                meta={**common, "valid_grids": list(aligned.valid_grids), **aligned.quality},
            )
        )
        # Only this run's pictures: the folder may hold others from an earlier backend.
        figures = list(aligned_path.parent.glob(f"{config.backend}_registration_*.png"))
        if aligned.qc_path:
            figures.append(Path(aligned.qc_path))
        for figure in sorted(figures):
            items.append(Item(sample_id=case.sample_id, role="figure", path=figure, meta=common))
        cases.append(
            {
                **common,
                "sample_id": case.sample_id,
                "aligned": str(aligned_path),
                "reference": str(case.reference_file),
                **aligned.quality,
            }
        )
    low_quality = [case["case_id"] for case in cases if case["quality_ok"] is False]
    return items, {"cases": cases, "low_quality": low_quality, "failed": failed}


# ── Stain normalization ─────────────────────────────────────────────────────


@workflow(
    "train_stain_normalizer",
    config=StainConfig,
    extra="stain",
    inputs=InputSpec(kind="reference patches or a folder of them", roles=("patch", "region", "core")),
)
def train_stain_normalizer(inputs: List[Item], output_dir: Path, *, config: StainConfig) -> Outputs:
    """Fit a stain normalizer to reference patches and save its weights.

    Reference patches should show the color that all other patches are to
    get. Only patches with at least ``fit_min_tissue`` tissue are used:
    Reinhard takes its color statistics from all of them, Macenko and Vahadane
    fit the stain vectors on a random sample (fixed seed) of up to
    ``max_train_patches``.

    Args:
        inputs (path, list of paths, or Result):
            Reference image patches, folders searched recursively for images
            below a subfolder named in ``stains``, or an earlier result whose
            patches of those stains are used.
        output_dir (path):
            Weights go to ``<output_dir>/stain_normalization/<method>_weights.npz``
            and replace earlier weights of that method.
        config (StainConfig, optional):
            Complete settings, or give fields as keywords (``method="reinhard"``).

    Returns:
        Result:
            One ``"weights"`` item. Pass the result as ``normalizer=`` to
            `normalize_stain`. ``summary`` has ``weights`` (the file) and
            ``method``.

    Raises:
        ExtractionError:
            If no image is found, or none holds enough tissue.
        DependencyError:
            If TIAToolbox is not installed.

    Examples:
        >>> import rocqipath as rp
        >>> weights = rp.train_stain_normalizer("reference_patches/", "results/", method="macenko")  # doctest: +SKIP
        >>> rp.normalize_stain("patches/", "results/", normalizer=weights)  # doctest: +SKIP

    """
    from rocqipath.tools.stain.batch import run_stain_normalization_train

    images = _paths(_matching_stains(inputs, config.stains))
    weights = Path(run_stain_normalization_train(images, str(output_dir), config))
    item = Item(sample_id=config.method, role="weights", path=weights, meta={"method": config.method})
    return [item], {"weights": str(weights), "method": config.method}


@workflow(
    "normalize_stain",
    config=StainConfig,
    extra="stain",
    inputs=InputSpec(kind="image patches or a folder of them", roles=("patch", "region", "core")),
)
def normalize_stain(
    inputs: List[Item],
    output_dir: Path,
    *,
    config: StainConfig,
    normalizer: Union[PathLike, Result, None] = None,
) -> Outputs:
    """Recolor image patches so their stain matches a trained normalizer.

    Images keep their pixel size and file format. An image that cannot be read
    or in which less than 10% is visibly stained (glass, very pale tissue) is
    reported, counted in ``summary["failed"]`` and not written. Its output from
    an earlier run, if any, stays on disk but is not in the result; use a new
    ``output_dir`` to be sure. With ``resume=True`` an
    existing output is kept only if it was made from the same source file with
    the same weights.

    Args:
        inputs (path, list of paths, or Result):
            Images to normalize, folders searched recursively for images whose
            path contains one of ``stains``, or an earlier result whose patches
            of those stains are used.
        output_dir (path):
            Normalized images go to ``<output_dir>/stain_normalization/<name>/``,
            where ``<name>`` joins the patch's relative path with ``__``. Files
            of the same name from an earlier run are replaced.
        normalizer (path or Result):
            Saved weights (``.npz``) or the result of
            `train_stain_normalizer`. The method is taken from the
            training result, or from a ``<method>_weights.npz`` filename, and
            otherwise from ``method``. Required.
        config (StainConfig, optional):
            Complete settings, or give fields as keywords (``resume=True``).

    Returns:
        Result:
            One ``"normalized"`` item per image written or kept, with
            ``source`` set to its input. Patches from an earlier result keep
            their ``magnification`` and ``meta`` (stain, patch ID, ...), so the
            result can be passed on to other workflows. ``summary`` has the counts
            ``processed``, ``skipped``, ``failed`` and ``total``, and
            ``failed_files``.

    Raises:
        TypeError:
            If ``normalizer`` is not given.
        ExtractionError:
            If no image is found, every image fails, or the weights are missing
            or were fitted with another method.
        DependencyError:
            If TIAToolbox is not installed.
        ValueError:
            If two input images would get the same output file.

    Examples:
        >>> import rocqipath as rp
        >>> rp.normalize_stain("patches/", "results/", normalizer="weights/macenko_weights.npz")  # doctest: +SKIP

    """
    from rocqipath.tools.stain.batch import output_paths, run_stain_normalization_apply
    from rocqipath.tools.stain.config import NORMALIZER_TYPES

    if normalizer is None:
        raise TypeError("normalize_stain() needs normalizer= (weights file or training result)")
    if isinstance(normalizer, Result):
        weights = normalizer.by_role("weights")[0].path
        config = config.replace(method=normalizer.config.method)
    else:
        weights = Path(normalizer)
        prefix = weights.name.split("_weights", 1)[0].lower()
        if weights.name.lower().endswith("_weights.npz") and prefix in NORMALIZER_TYPES:
            config = config.replace(method=prefix)
    given = {Path(item.path): item for item in _matching_stains(inputs, config.stains)}
    images = list(given)
    summary = run_stain_normalization_apply(images, str(output_dir), config, weights)
    items = [
        Item(
            sample_id=path.parent.name,
            role="normalized",
            path=path,
            magnification=given[source].magnification if source in given else None,
            source=source,
            meta=dict(given[source].meta) if source in given else {},
        )
        for source, path in output_paths(images, config.stains, str(output_dir))
        if str(source) not in summary["failed_files"]
    ]
    return items, summary


# ── Analysis ────────────────────────────────────────────────────────────────


@workflow(
    "quantify_ihc",
    config=QuantifyIHCConfig,
    extra="cellpose",
    inputs=InputSpec(kind="IHC slides or a folder of them", roles=("aligned", "region", "core", "normalized")),
)
def quantify_ihc(
    inputs: List[Item],
    output_dir: Path,
    *,
    config: QuantifyIHCConfig,
    compare_to: Optional[PathLike] = None,
) -> Outputs:
    """IHC quantification: positive and negative cells on DAB-stained slides.

    Each slide is read at ``target_magnification`` in ``patch_size`` tiles. In
    every tile with enough tissue the Cellpose model outlines all cells, and each
    cell is called positive when the mean optical density of its brown (DAB) stain
    reaches ``dab_threshold``. Positive cells, negative cells, their percentage,
    the tissue area and the density of positive cells are added up per slide.
    ``detector="threshold"`` works without a model but finds positive cells only.
    The docstring of ``rocqipath.analysis.ihc.quantifier`` explains both methods
    and their limits.

    With ``compare_to``, two slides (e.g. real and predicted IHC) are analysed on
    the same tiles and compared in an Excel sheet. The real slide's numbers are
    those of analysing it alone; predicted cells also count where only the
    prediction has tissue.

    A folder and a list of slides behave the same: a slide that cannot be
    analysed is listed in ``summary["failed"]`` and the others go on. Slides with
    the same file name (such as ``region_001.tif`` of two slides) get their
    parent folder's name in front, so no result replaces another. A later run
    into the same ``output_dir`` does replace results of the same name.

    Args:
        inputs (path, list of paths, or Result):
            One slide, several slides, a folder of slides, or an earlier
            result whose aligned slides, regions, cores or stain-normalized
            images are analysed. The magnification recorded in an earlier result
            is used unless ``source_magnification`` is given.
        output_dir (path):
            Results go to ``<output_dir>/ihc_quantification/``.
        compare_to (path, optional):
            A second slide to compare against the single input slide. Output is
            named ``<input>_vs_<second>`` after the file stems, so use another
            ``output_dir`` for each prediction with the same file name.
        config (QuantifyIHCConfig, optional):
            Complete settings, or give fields as keywords (``label="CD8"``).

    Returns:
        Result:
            A ``"count"`` item for each results JSON and Excel file, a ``"cells"``
            item for each table of cells, a ``"figure"`` item for each tile figure,
            and a ``"summary"`` item for the JSON listing all slides (folders and
            lists).
            ``summary["results"]`` lists each slide's numbers;
            in comparison mode ``summary["result"]`` holds the paired numbers.
            Their keys are described on ``IHCQuantifier.quantify_slide`` and
            ``quantify_slide_pair``. ``summary["failed"]`` lists slides that could
            not be analysed, with the reason.

    Raises:
        ExtractionError:
            If there is no slide, or no slide could be analysed.
        ImportError:
            If ``detector="cellpose"`` and the ``cellpose`` extra is not
            installed.
        FileNotFoundError:
            If ``cellpose_weights_path`` does not exist.
        ValueError:
            If ``compare_to`` is used with more than one input, the two slides
            differ in size at ``target_magnification``, or the objective of one
            of them is unknown or below ``target_magnification``.
        PIL.UnidentifiedImageError:
            If one of the two slides of a comparison cannot be read.

    Examples:
        >>> import rocqipath as rp
        >>> result = rp.quantify_ihc("cd8_slides/", "results/", label="CD8", source_magnification=40)  # doctest: +SKIP
        >>> [r["percent_positive"] for r in result.summary["results"]]  # doctest: +SKIP
        [12.4, 30.1]

    """
    from rocqipath.analysis.ihc.quantifier import IHCQuantifier

    paths = _paths(inputs)
    if compare_to is not None and (len(paths) != 1 or paths[0].is_dir()):
        raise ValueError("compare_to= compares one slide with one slide; pass a single input file")
    quantifier = IHCQuantifier(config, output_dir=str(output_dir))
    if compare_to is not None:
        result = quantifier.quantify_slide_pair(
            str(paths[0]), str(compare_to), source_magnification=inputs[0].magnification
        )
        summary: Dict[str, Any] = {"result": result, "failed": []}
    else:
        known = {Path(item.path): item.magnification for item in inputs if item.magnification}
        summary = {"results": quantifier.quantify_batch(paths, magnifications=known), "failed": quantifier.failed}
    root = output_dir / "ihc_quantification"  # holds only the batch JSON; each slide has a subfolder
    items: List[Item] = []
    for path in quantifier.outputs:
        role = "summary" if path.parent == root else {".png": "figure", ".csv": "cells"}.get(path.suffix, "count")
        items.append(Item(sample_id=path.parent.name, role=role, path=path))
    return items, summary


# ── Figures ─────────────────────────────────────────────────────────────────


@workflow(
    "compare",
    config=CompareConfig,
    extra="viz",
    inputs=InputSpec(kind="three slides: H&E, ground-truth IHC and predicted IHC"),
)
def compare(inputs: List[Item], output_dir: Path, *, config: CompareConfig) -> Outputs:
    """Make publication figures comparing H&E, ground-truth IHC and predicted IHC.

    Saves one full-view figure with the three slides side by side, plus
    zoomed crops of the same box in all three at each requested anchor and
    zoom, and optionally random tissue crops (with their coordinates in a
    JSON sidecar). Running again with the same slides and settings keeps the
    PNG figures that exist, so interrupted runs resume; figures of other slides
    or settings under the same name are replaced. Use one folder or
    ``figure_name`` per case.

    For crops, the three images must show the same field on the same pixel grid,
    e.g. an H&E, its aligned IHC and a prediction made from it. They are read with
    Pillow (TIFF, PNG, JPEG), so scanner formats such as ``.ndpi`` must be
    exported first.

    Args:
        inputs (list of three paths, or one manifest JSON):
            ``[he, ground_truth, prediction]`` image paths, or a case manifest
            whose ``stains`` hold the paths ``gt_he``, ``gt_ihc`` and
            ``prediction_ihc``. Relative paths start at the working directory.
        output_dir (path):
            Figures go directly into this folder, named after ``figure_name``.
        config (CompareConfig, optional):
            Complete settings, or give fields as keywords (``zooms=["20x"]``).

    Returns:
        Result:
            One ``"figure"`` item per file of this run: the figures and, with
            random crops, the coordinates JSON. ``summary["figures"]`` is their
            number.

    Raises:
        SlideNotFoundError:
            If an image named in the manifest does not exist. A missing direct
            path raises ``FileNotFoundError``, its base class.
        ValueError:
            If ``inputs`` is neither form, the manifest is incomplete, or the
            image sizes differ by more than 5% while crops are drawn.

    Examples:
        >>> import rocqipath as rp
        >>> rp.compare(["he.tif", "cd8.tif", "cd8_pred.tif"], "figures/", dpi=300)  # doctest: +SKIP

    """
    from rocqipath.visualization.comparison import visualize_side_by_side

    given = _paths(inputs)
    if len(given) == 1 and given[0].suffix.lower() == ".json":
        from rocqipath.io.manifest import load_manifest

        stains = load_manifest(str(given[0]))["stains"]
        paths = [stains["gt_he"], stains["gt_ihc"], stains["prediction_ihc"]]
    elif len(given) == 3:
        paths = [str(p) for p in given]
    else:
        raise ValueError("compare expects [he, ground_truth, prediction] or one manifest JSON")
    figures = visualize_side_by_side(*paths, output_dir / config.figure_name, config)
    items = [Item(sample_id=Path(paths[0]).stem, role="figure", path=path) for path in figures]
    return items, {"figures": len(items)}


@workflow(
    "overlay_markers",
    config=OverlayConfig,
    extra="viz",
    inputs=InputSpec(kind="a case folder with one subfolder per marker, or a folder of cases"),
)
def overlay_markers(inputs: List[Item], output_dir: Path, *, config: OverlayConfig) -> Outputs:
    """Layer color masks of several IHC markers over a base marker.

    Each case folder holds one subfolder of patches per marker with the
    same filenames. For every shared filename, each marker's stain is
    turned into a colored mask and the combinations in ``config`` are
    rendered as composite and/or grid figures. Patches must already be
    aligned and equal in size.

    A marker is found by its hue. The default range fits brown (DAB) stains;
    give H&E its own range, as in the example. When a marker is not found on
    any patch of a case, a warning is logged and the marker is listed in
    ``summary["empty_markers"]``.

    Args:
        inputs (path):
            One case folder, a folder whose subfolders are cases, or a list of
            these. Case names must differ.
        output_dir (path):
            Figures go to ``<output_dir>/visualization/<case>/``.
        config (OverlayConfig):
            Markers and combinations to draw; these have no defaults.

    Returns:
        Result:
            One ``"figure"`` item per figure of this run, drawn now or kept.
            ``summary`` has ``patches_processed``, ``figures_saved`` (drawn now),
            ``empty_markers`` and ``skipped`` (why the case was left out, or
            ``None``). For several cases it maps each case name to these.

    Raises:
        ExtractionError:
            If no case folder is found, no case can be drawn (e.g. a marker
            folder is missing), or the images of one patch differ in size.
        ValueError:
            If two cases have the same name.

    Examples:
        >>> import rocqipath as rp
        >>> rp.overlay_markers(  # doctest: +SKIP
        ...     "case01/", "figures/",
        ...     markers={
        ...         "he": rp.MarkerProfile(color=(0, 0, 255), hue_range=(110, 179)),
        ...         "cd8": rp.MarkerProfile(color=(255, 0, 0)),
        ...     },
        ...     combinations=[rp.OverlayCombo(base="he", overlays=["cd8"])],
        ... )

    """
    from rocqipath.io.output import safe_name
    from rocqipath.utils.exceptions import ExtractionError
    from rocqipath.visualization.overlays import find_cases, process_ihc_overlay

    found = [find_cases(folder, config) for folder in _paths(inputs)]
    cases = [case for folder_cases, _single in found for case in folder_cases]
    names = [safe_name(case.name) for case in cases]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ValueError(f"Several cases would be written to the same folder: {', '.join(repeated)}")
    results = process_ihc_overlay(cases, config, str(output_dir))
    items = [
        Item(sample_id=path.parent.name, role="figure", path=path)
        for result in results.values()
        for path in result.pop("figures")
    ]
    if not items:
        reasons = "; ".join(f"{case.name}: {result['skipped']}" for case, result in results.items())
        raise ExtractionError(f"overlay_markers drew nothing. {reasons}")
    if len(found) == 1 and found[0][1]:
        return items, results[cases[0]]
    return items, {case.name: result for case, result in results.items()}


__all__ = [
    "align",
    "compare",
    "extract_patches",
    "extract_tissue",
    "extract_tma",
    "normalize_stain",
    "overlay_markers",
    "quantify_ihc",
    "train_stain_normalizer",
]
