"""Settings of the ``extract_tissue``, ``extract_tma`` and ``extract_patches`` workflows.

Each workflow has one config class whose fields can also be passed to the
workflow as keywords. Values are checked when the object is created, so a wrong
setting stops the run before any slide is opened. Magnifications are objective
magnifications (20 means 20x); lengths are pixels at the target magnification
unless stated otherwise; fractions run from 0 to 1.

"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Literal, Optional, Tuple

from rocqipath.io.magnification import DEFAULT_TARGET_MAGNIFICATION
from rocqipath._internal.validation import (
    require,
    validate_fraction,
    validate_positive,
)

from rocqipath._internal.base_config import ADVANCED, BaseConfig

DEFAULT_REFERENCE_FILENAME_PATTERN = (
    r"^(?P<sample_id>.+?)"
    r"(?:_he|__he__s\d+)"
    r"\.(?:tif|tiff|svs|ndpi|mrxs)$"
)


@dataclass
class _RegionExtractionConfig(BaseConfig):
    """Settings shared by tissue and TMA extraction.

    Args:
        target_magnification (float):
            Objective magnification of the saved images. Default 20. Higher
            keeps more detail and makes larger files; it cannot exceed the
            magnification the slide was scanned at.
        detection_magnification (float):
            Magnification of the small copy of the slide in which tissue is
            searched. Default 1.25. Raise it when small pieces are missed;
            detection then takes longer.
        source_magnification (float, optional):
            Magnification the slides were scanned at. Leave empty to read it
            from each slide. When set it is used for every slide, even if the
            slide says something else (a warning is logged then, and the pixel
            size the slide records is ignored as well).
        preview_scale (float):
            Size of the JPEG preview relative to the saved image. Default 0.2.
        min_area_fraction (float):
            Smallest accepted piece as a fraction of the slide area. Default
            0.0005.
        tif_tile (bool):
            Store the TIFF in tiles, which viewers need to open large images
            quickly.
        tif_pyramid (bool):
            Store smaller copies in the same file for fast zooming.
        tif_compression (str):
            libvips compression name. Default ``"lzw"``, which loses nothing.
            ``"jpeg"`` gives much smaller files and changes pixel values.
        tif_quality (int):
            Quality from 1 to 100 for lossy compression. Default 99; no effect
            with ``"lzw"``.
        skip_existing (bool):
            Keep files of an earlier run that came from the same slide with
            the same box, magnification and image settings; anything else is
            written again. Turn off to rewrite everything.
        detector ({"otsu", "semantic"}):
            Tissue detector. ``"otsu"`` thresholds the brightness of a small
            copy of the slide and needs no model. ``"semantic"`` runs a
            TIAToolbox segmentation model (install the ``semantic`` extra).
        semantic_model (str):
            TIAToolbox model name used when ``detector="semantic"``.
        semantic_weights_path (str, optional):
            Local weights file to use instead of the download.
        semantic_device ({"auto", "cpu", "cuda"}):
            Where the model runs; ``"auto"`` uses the GPU when there is one.
        semantic_batch_size (int):
            Tiles per inference batch. Default 4. Raise it for speed, lower it
            when the GPU runs out of memory.
        semantic_num_workers (int):
            Data-loader processes. Default 0 (load in the main process).
        semantic_source_mpp (float, optional):
            Level-0 pixel size in micrometres given to the model. Leave empty
            to use the slide's own value, or the one implied by its
            magnification.

    """

    target_magnification: float = DEFAULT_TARGET_MAGNIFICATION
    detection_magnification: float = 1.25
    source_magnification: Optional[float] = None
    preview_scale: float = field(default=0.2, metadata=ADVANCED)
    min_area_fraction: float = 0.0005
    tif_tile: bool = field(default=True, metadata=ADVANCED)
    tif_pyramid: bool = field(default=True, metadata=ADVANCED)
    tif_compression: str = field(default="lzw", metadata=ADVANCED)
    tif_quality: int = field(default=99, metadata=ADVANCED)
    skip_existing: bool = True
    detector: Literal["otsu", "semantic"] = "otsu"
    semantic_model: str = field(default="fcn-tissue_mask", metadata=ADVANCED)
    semantic_weights_path: Optional[str] = field(default=None, metadata=ADVANCED)
    semantic_device: Literal["auto", "cpu", "cuda"] = field(default="auto", metadata=ADVANCED)
    semantic_batch_size: int = field(default=4, metadata=ADVANCED)
    semantic_num_workers: int = field(default=0, metadata=ADVANCED)
    semantic_source_mpp: Optional[float] = field(default=None, metadata=ADVANCED)

    def __post_init__(self) -> None:
        """Check the shared fields.

        Raises:
            ValueError:
                If a field is out of range.

        """
        validate_fraction(
            self.min_area_fraction,
            name="min_area_fraction",
            message=f"min_area_fraction must be in [0, 1]; got {self.min_area_fraction}",
        )
        validate_positive(
            self.preview_scale,
            name="preview_scale",
            message=f"preview_scale must be > 0; got {self.preview_scale}",
        )
        require(
            1 <= self.tif_quality <= 100,
            f"tif_quality must be in [1, 100]; got {self.tif_quality}",
        )
        validate_positive(
            self.target_magnification,
            name="target_magnification",
        )
        validate_positive(
            self.detection_magnification,
            name="detection_magnification",
        )
        require(
            self.detection_magnification <= self.target_magnification,
            "detection_magnification cannot exceed target_magnification",
        )
        if self.source_magnification is not None:
            validate_positive(
                self.source_magnification,
                name="source_magnification",
                message="source_magnification must be > 0 when supplied",
            )
        require(
            self.detector in {"otsu", "semantic"},
            f"detector must be 'otsu' or 'semantic'; got {self.detector!r}",
        )
        require(bool(self.semantic_model.strip()), "semantic_model cannot be empty")
        require(
            self.semantic_device in {"auto", "cpu", "cuda"},
            "semantic_device must be 'auto', 'cpu', or 'cuda'",
        )
        require(
            self.semantic_batch_size >= 1,
            "semantic_batch_size must be >= 1",
        )
        require(
            self.semantic_num_workers >= 0,
            "semantic_num_workers must be >= 0",
        )
        if self.semantic_source_mpp is not None:
            validate_positive(
                self.semantic_source_mpp,
                name="semantic_source_mpp",
                message="semantic_source_mpp must be > 0 when supplied",
            )


@dataclass
class ExtractTissueConfig(_RegionExtractionConfig):
    """Settings for `rocqipath.extract_tissue`.

    Every separate piece of tissue on a slide becomes its own TIFF with a
    preview and a manifest. The fields are those of the shared region settings;
    only the default size limit is larger, since whole sections are expected.

    Args:
        min_area_fraction (float):
            Smallest accepted piece as a fraction of the slide area. Default
            0.005 (half a percent). Raise it to drop debris, lower it to keep
            small biopsies.

    Examples:
        >>> ExtractTissueConfig(target_magnification=10.0, source_magnification=40.0)  # doctest: +ELLIPSIS
        ExtractTissueConfig(target_magnification=10.0, ...)

    """

    min_area_fraction: float = 0.005


@dataclass
class ExtractTMAConfig(_RegionExtractionConfig):
    """Settings for `rocqipath.extract_tma`.

    Detects round tissue-microarray cores on each H&E slide and cuts the
    same cores out of every matching IHC slide of that block.

    Args:
        stains (list of str):
            Stains to extract, matched against file names (e.g. ``["HE", "CD8"]``).
            ``["all"]`` extracts every stain on the built-in list (H&E, CD3,
            CD8, CD31, CD56, CD68, CD163, CAIX, MECA79, MHC1, PDL1). Name any
            other marker here, or its slides are reported as failed.
        only_circles (bool):
            Accept only round pieces of tissue. Turn off for damaged or
            irregular cores.
        min_circularity (float):
            Smallest accepted ``4πA/P²``, which is 1 for a circle. Default
            0.7. Lower it when cores with ragged edges are missed.
        per_stain_detection (bool):
            Find the cores on each IHC slide itself (Otsu detector only). Off
            cuts the H&E boxes from every stain.
        fallback_to_he (bool):
            Use the H&E boxes when the cores found on an IHC slide do not match
            the H&E cores in number and arrangement. Off keeps the slide's own
            boxes, whose numbers may then differ from the H&E numbers.
        box_scale (float):
            Enlarges each box around its centre; 1.2 adds 10 % on every side.
            Default 1.
        ihc_enhance (bool):
            Raise contrast and brown saturation of IHC slides for detection.
            Saved images are not changed.
        clahe_clip_limit (float):
            Contrast limit of that step (OpenCV CLAHE). Higher is stronger.
        clahe_tile_size (tuple of int):
            Number of CLAHE tiles across and down the detection image.
        min_aspect_ratio (float):
            Smallest accepted short/long side ratio of a core. Used by the
            semantic detector only.
        min_solidity (float):
            Smallest accepted core area divided by the area of its convex
            hull. Used by the semantic detector only.
        min_relative_area (float):
            Smallest accepted core area relative to the median core of the
            slide. Used by the semantic detector only.
        max_relative_area (float):
            Largest accepted core area relative to the median core of the
            slide. Used by the semantic detector only.

    Examples:
        >>> ExtractTMAConfig(stains=["HE", "Ki67"], box_scale=1.1)  # doctest: +ELLIPSIS
        ExtractTMAConfig(...)

    """

    stains: List[str] = field(default_factory=lambda: ["all"])
    only_circles: bool = True
    min_circularity: float = 0.70
    per_stain_detection: bool = True
    fallback_to_he: bool = True
    box_scale: float = 1.0
    ihc_enhance: bool = True
    clahe_clip_limit: float = field(default=3.0, metadata=ADVANCED)
    clahe_tile_size: Tuple[int, int] = field(default_factory=lambda: (8, 8), metadata=ADVANCED)
    min_aspect_ratio: float = field(default=0.90, metadata=ADVANCED)
    min_solidity: float = field(default=0.95, metadata=ADVANCED)
    min_relative_area: float = field(default=0.80, metadata=ADVANCED)
    max_relative_area: float = field(default=1.20, metadata=ADVANCED)

    def __post_init__(self) -> None:
        """Check the shared fields, then the TMA fields.

        Raises:
            ValueError:
                If a field is out of range.

        """
        super().__post_init__()
        validate_fraction(
            self.min_circularity,
            name="min_circularity",
            message=f"min_circularity must be in [0, 1]; got {self.min_circularity}",
        )
        validate_positive(
            self.box_scale,
            name="box_scale",
            message=f"box_scale must be > 0; got {self.box_scale}",
        )
        validate_positive(
            self.clahe_clip_limit,
            name="clahe_clip_limit",
            message=f"clahe_clip_limit must be > 0; got {self.clahe_clip_limit}",
        )
        validate_fraction(self.min_aspect_ratio, name="min_aspect_ratio")
        validate_fraction(self.min_solidity, name="min_solidity")
        validate_positive(self.min_relative_area, name="min_relative_area")
        validate_positive(self.max_relative_area, name="max_relative_area")
        require(
            self.min_relative_area <= self.max_relative_area,
            "min_relative_area cannot exceed max_relative_area",
        )


@dataclass
class ExtractPatchesConfig(BaseConfig):
    """Settings for `rocqipath.extract_patches`.

    A window moves over each reference slide and its aligned slide, and the
    pairs with enough tissue are saved.

    Args:
        biomarker_folders (list of str):
            Markers to process. Empty (the default) processes every marker of
            the aligned input.
        reference_pattern (str):
            Regex for reference file names with a named ``sample_id`` group.
            Only used with a plain folder of aligned slides.
        reference_name (str):
            Name of the reference stain in output file names. Default ``"he"``.
        moving_name (str):
            Name of the aligned stain in output file names. Default ``"ihc"``.
        patch_size (int):
            Patch edge in pixels at the target magnification. Default 512.
        stride (int, optional):
            Step between patches in pixels at the target magnification.
            Default ``patch_size``. Smaller gives overlapping patches, larger
            leaves gaps.
        tissue_threshold (float):
            Smallest tissue fraction of a saved patch. Default 0.5. Lower it to
            keep patches at the edge of the tissue.
        max_workers (int):
            Number of slide pairs processed at the same time. Default 1.
        target_magnification (float):
            Objective magnification of the patches. Default 20.
        reference_source_magnification (float, optional):
            Magnification the reference slides were scanned at. Leave empty to
            read it from each slide. If it contradicts the objective in the
            slide, the recorded pixel size is ignored as well.
        target_source_magnification (float, optional):
            Magnification of the aligned slides. Leave empty to derive it from
            their size relative to the reference slide.
        dimension_tolerance (float):
            Largest accepted relative difference in size between the two
            slides at the target magnification. Default 0.01 (1 %).

    Examples:
        >>> ExtractPatchesConfig(patch_size=256, stride=128).stride
        128

    """

    biomarker_folders: List[str] = field(default_factory=list)
    reference_pattern: str = field(default=DEFAULT_REFERENCE_FILENAME_PATTERN, metadata=ADVANCED)
    reference_name: str = "he"
    moving_name: str = "ihc"
    patch_size: int = 512
    stride: Optional[int] = None
    tissue_threshold: float = 0.5
    max_workers: int = 1
    target_magnification: float = DEFAULT_TARGET_MAGNIFICATION
    reference_source_magnification: Optional[float] = None
    target_source_magnification: Optional[float] = None
    dimension_tolerance: float = field(default=0.01, metadata=ADVANCED)

    def __post_init__(self) -> None:
        """Fill in the stride and check the fields.

        Raises:
            ValueError:
                If a field is out of range, or ``reference_pattern`` is not a
                regex with a ``sample_id`` group.

        """
        validate_positive(
            self.patch_size,
            name="patch_size",
            message=f"patch_size must be > 0; got {self.patch_size}",
        )
        if self.stride is None:
            self.stride = self.patch_size
        validate_positive(
            self.stride,
            name="stride",
            message=f"stride must be > 0; got {self.stride}",
        )
        validate_fraction(
            self.tissue_threshold,
            name="tissue_threshold",
            message=f"tissue_threshold must be in [0, 1]; got {self.tissue_threshold}",
        )
        require(
            self.max_workers >= 1,
            f"max_workers must be >= 1; got {self.max_workers}",
        )
        validate_positive(
            self.target_magnification,
            name="target_magnification",
        )
        for name, value in (
            (
                "reference_source_magnification",
                self.reference_source_magnification,
            ),
            (
                "target_source_magnification",
                self.target_source_magnification,
            ),
        ):
            if value is not None:
                validate_positive(
                    value,
                    name=name,
                    message=f"{name} must be > 0 when supplied",
                )
        require(
            self.reference_name != self.moving_name,
            "reference_name and moving_name must differ, or both stains get the same file names",
        )
        validate_fraction(
            self.dimension_tolerance,
            name="dimension_tolerance",
        )
        try:
            compiled = re.compile(self.reference_pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"reference_pattern is not a valid regex: {exc}") from exc
        require(
            "sample_id" in compiled.groupindex,
            "reference_pattern must define named group 'sample_id'. "
            f"Pattern: {self.reference_pattern!r}",
        )


__all__ = [
    "DEFAULT_REFERENCE_FILENAME_PATTERN",
    "ExtractPatchesConfig",
    "ExtractTMAConfig",
    "ExtractTissueConfig",
]
