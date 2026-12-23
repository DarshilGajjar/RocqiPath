"""Settings of the alignment workflow and its two backends.

`AlignConfig` holds everything `rocqipath.align` needs; the settings of each
backend are nested in it as `ValisOptions` and `TiaOptions`. Set
a nested value with a double underscore, for example
``rp.align(..., tia__min_ncc_threshold=0.4)``. Only the options of the backend
that runs have an effect, except ``valis__keep_diagnostics``, which applies to
both.

Three kinds of size appear here and are not interchangeable: a magnification
(physical, such as 20x), a pyramid level (0 is full resolution; what it means
depends on the slide), and thumbnail pixels (the small images registration is
computed on).

"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Literal, Optional

from rocqipath.io.magnification import DEFAULT_TARGET_MAGNIFICATION
from rocqipath.io.naming import (
    DEFAULT_MOVING_NAME,
    DEFAULT_REFERENCE_NAME,
    build_filename_pattern,
)
from rocqipath._internal.validation import require, validate_positive

from rocqipath._internal.base_config import ADVANCED, BaseConfig

#: Values of ``AlignConfig.transforms``: every stage, or the rigid stage only.
TRANSFORM_MODES = ("all", "rigid")


@dataclass
class AlignConfig(BaseConfig):
    r"""Settings for `rocqipath.align`: pairing, registration, export and QC.

    Folder input is expected to look like this, with one pair folder per stain::

        wsi_input/
        ├── cd8/
        │   ├── reference/
        │   │   ├── sample_0001_reference.tiff
        │   │   └── sample_0002_reference.tiff
        │   └── moving/
        │       ├── sample_0001_moving.tiff
        │       └── sample_0002_moving.tiff
        └── panck/
            ├── reference/
            └── moving/

    ``reference_name`` and ``moving_name`` are both the subfolder names and the
    last part of the file names. With ``reference_name="he"`` and
    ``moving_name="cd8"`` the first pair is ``cd8/he/sample_0001_he.tiff`` and
    ``cd8/cd8/sample_0001_cd8.tiff``. Slides with the same sample ID in one pair
    folder form a pair; files that do not match are logged and skipped.

    Args:
        pair_folders (list of str):
            Pair folders to process, by name. Empty (default) processes every
            subfolder that contains a reference or moving folder.
        reference_name (str):
            Subfolder and file-name token of the fixed slides, for example
            ``"he"``. Default ``"reference"``. Case does not matter in file
            names.
        moving_name (str):
            Subfolder and file-name token of the slides that are moved, for
            example ``"cd8"``. Default ``"moving"``. Must differ from
            ``reference_name``. It also names the output folder when two slides
            are given directly.
        filename_pattern (str or None):
            Regular expression that splits a file name into the named groups
            ``sample_id`` and ``role``, for names that do not follow
            ``<sample_id>_<role>.<ext>``. Case is ignored. ``None`` (default)
            builds that standard pattern from the two names above.
        backend ({"valis", "tia"}):
            Registration method.

            ``"valis"`` (default) fits a rigid transform and then warps the
            slide locally, so it can follow stretched or folded tissue. Needs
            the ``valis`` extra.

            ``"tia"`` uses TIAToolbox: U-Net tissue masks, a rotation search and
            deep features. One affine transform for the whole slide. Needs the
            ``tia`` extra.
        transforms ({"all", "rigid"}):
            Which stages run. ``"all"`` (default) runs every stage of the
            backend. ``"rigid"`` keeps rotation and shift only: VALIS skips its
            non-rigid and micro passes, TIAToolbox skips its deep-feature step.
        aligned_wsi_level (int):
            Reference pyramid level the aligned slide is exported at. Default 0,
            full resolution. Each step up makes the file smaller, faster to
            write and less detailed. It does not change how the registration is
            computed.
        patch_size (int):
            Not used; kept so existing calls and settings files still work.
            `rocqipath.extract_patches` has its own ``patch_size``.
        grid_density (int):
            Rows and columns of the tissue grid reported as ``valid_grids``.
            Default 1 (the whole slide is one cell). Does not affect the
            aligned slide.
        target_magnification (float):
            Lowest accepted scan magnification; the two slides' sizes are also
            compared at it. Default 20. A slide
            scanned below it is rejected. The aligned slide keeps the reference
            slide's own magnification.
        reference_source_magnification (float or None):
            Level-0 magnification of the reference slides. ``None`` (default)
            reads the objective power or the RocqiPath manifest beside the
            file, or derives it from the pixel size. A value here wins over
            the metadata: set it for slides that record nothing, or a wrong
            objective. If it contradicts the recorded objective, the recorded
            pixel size is ignored as well.
        moving_source_magnification (float or None):
            The same for the moving slides. The two may differ, for example a
            40x H&E and a 20x IHC. A wrong value makes TIAToolbox
            compare the tissue at different sizes.
        max_physical_field_ratio (float or None):
            Warn when one slide covers more than this many times the width or
            height of the other, which often means a wrong magnification or a
            wrong pair. At least 1. ``None`` (default) never warns. Registration
            runs either way.
        valis (ValisOptions):
            Settings for ``backend="valis"``, for example
            ``valis__max_acceptable_error_um=100``.
        tia (TiaOptions):
            Settings for ``backend="tia"``, for example ``tia__device="cpu"``.
        qc_enabled (bool):
            Also save ``<case>_center_qc.png``, the centers of the reference and
            aligned slides side by side. Default ``False``.
        qc_output_dir (str or None):
            Folder for those figures. ``None`` (default) puts each one in its
            case folder.
        qc_reference_level (int):
            Reference pyramid level that sets the field of view of the QC
            figure. Default 0. Higher shows more tissue in less detail.
        qc_patch_size (int):
            Side of each QC panel in pixels. Default 1024. Larger shows more
            tissue.
        qc_reference_read_level (int):
            Pyramid level the reference panel is read from. Default 0, the
            sharpest; raise it if a large field of view needs too much memory.
        qc_moving_read_level (int):
            The same for the aligned slide. It has no effect on slides written
            by `align`, because OpenSlide sees only one level in them.
        qc_dpi (int):
            Resolution of the QC figure. Default 300.
        dry_run (bool):
            Only list the pairs that would be aligned in the log. Default
            ``False``. No slide is opened and no item is returned.

    Raises:
        ValueError:
            If the names are empty or equal, ``filename_pattern`` is not a valid
            expression with both groups, or a value is out of range.

    Examples:
        Align every CD8 slide to its H&E slide with the default backend:

        >>> import rocqipath as rp
        >>> result = rp.align("wsi_input/", "results/", reference_name="he", moving_name="cd8")  # doctest: +SKIP

        Use file names that do not follow the standard pattern:

        >>> cfg = AlignConfig(
        ...     reference_name="he",
        ...     moving_name="cd8",
        ...     filename_pattern=r"(?P<role>he|cd8)-(?P<sample_id>.+)\.svs$",
        ... )

        State the scan magnification of slides without metadata:

        >>> cfg = AlignConfig(reference_source_magnification=40, moving_source_magnification=20)

        Use TIAToolbox, demand a better match and save QC figures:

        >>> cfg = AlignConfig(backend="tia", tia={"min_ncc_threshold": 0.4}, qc_enabled=True)

    """

    pair_folders: List[str] = field(default_factory=list)

    reference_name: str = DEFAULT_REFERENCE_NAME
    moving_name: str = DEFAULT_MOVING_NAME
    filename_pattern: Optional[str] = field(default=None, metadata=ADVANCED)

    backend: Literal["valis", "tia"] = "valis"

    transforms: Literal["all", "rigid"] = "all"

    aligned_wsi_level: int = field(default=0, metadata=ADVANCED)

    patch_size: int = field(default=1024, metadata=ADVANCED)
    grid_density: int = field(default=1, metadata=ADVANCED)

    target_magnification: float = DEFAULT_TARGET_MAGNIFICATION

    reference_source_magnification: Optional[float] = None
    moving_source_magnification: Optional[float] = None

    max_physical_field_ratio: Optional[float] = field(default=None, metadata=ADVANCED)

    valis: "ValisOptions" = field(default_factory=lambda: ValisOptions(), metadata=ADVANCED)
    tia: "TiaOptions" = field(default_factory=lambda: TiaOptions(), metadata=ADVANCED)

    qc_enabled: bool = False
    qc_output_dir: Optional[str] = field(default=None, metadata=ADVANCED)

    qc_reference_level: int = field(default=0, metadata=ADVANCED)
    qc_patch_size: int = field(default=1024, metadata=ADVANCED)
    qc_reference_read_level: int = field(default=0, metadata=ADVANCED)
    qc_moving_read_level: int = field(default=0, metadata=ADVANCED)
    qc_dpi: int = 300

    dry_run: bool = False

    def __post_init__(self) -> None:
        """Build the nested options and the filename pattern, then check every value.

        Raises:
            ValueError:
                If any setting is invalid. No slide is opened.

        """
        if isinstance(self.valis, dict):
            self.valis = ValisOptions.from_dict(self.valis)
        if isinstance(self.tia, dict):
            self.tia = TiaOptions.from_dict(self.tia)
        require(
            self.backend in {"valis", "tia"},
            f"backend must be 'valis' or 'tia'; got {self.backend!r}",
        )
        require(
            self.transforms in TRANSFORM_MODES,
            f"transforms must be 'all' or 'rigid'; got {self.transforms!r}",
        )

        require(
            bool(self.reference_name and self.moving_name),
            "reference_name and moving_name must be non-empty strings.",
        )

        require(
            self.reference_name.lower() != self.moving_name.lower(),
            f"reference_name and moving_name must differ; "
            f"both were {self.reference_name!r}.",
        )

        if self.filename_pattern is None:
            self.filename_pattern = build_filename_pattern(self.reference_name, self.moving_name)
        try:
            compiled = re.compile(self.filename_pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"filename_pattern is not a valid regex: {exc}") from exc
        for group_name in ("sample_id", "role"):
            require(
                group_name in compiled.groupindex,
                f"filename_pattern must define named group '{group_name}'. Pattern: "
                f"{self.filename_pattern!r}",
            )

        validate_positive(self.target_magnification, name="target_magnification")
        require(
            self.max_physical_field_ratio is None or self.max_physical_field_ratio >= 1,
            "max_physical_field_ratio must be >= 1 or None",
        )
        for name in ("reference_source_magnification", "moving_source_magnification"):
            if getattr(self, name) is not None:
                validate_positive(
                    getattr(self, name), name=name, message=f"{name} must be > 0 when supplied"
                )


@dataclass
class ValisOptions(BaseConfig):
    """Settings for the VALIS backend (``backend="valis"``).

    VALIS works on processed (gray, normalized) copies of the slides. Fields
    ending in ``_px`` are the longest side of such copies, not of the slide.
    Raising them can improve accuracy and costs memory and time. The defaults
    are VALIS's own.

    The registration error is reported as ``quality_score`` in micrometres.
    Set ``max_acceptable_error_um`` to have it judged; without a limit
    ``quality_ok`` is ``None``.

    Args:
        max_processed_image_dim_px (int):
            Image size for feature matching and the rigid transform. Default
            512. Raise it when small or sparse tissue gives too few matches.
        max_non_rigid_reg_dim_px (int):
            Image size for the non-rigid warp. Default 2048. Higher follows
            finer deformation.
        max_image_dim_px (int):
            Largest image VALIS keeps in memory and saves while working. Default
            1024.
        thumbnail_size (int):
            Size of the result thumbnails in the ``valis/`` folder. Default 512.
        align_to_reference (bool):
            Warp the moving slide directly onto the reference. Default ``True``.
            With only two slides both values give the same alignment.
        norm_method (str or None):
            How VALIS equalizes brightness between the slides before the
            non-rigid stage. Default ``"img_stats"``. ``None`` leaves VALIS's
            default.
        crop (str or None):
            Area of the exported slide. ``"reference"`` (default, also used for
            ``None``) gives exactly the reference slide's canvas. ``"overlap"``
            keeps only the area both slides cover; that file no longer shares
            the reference slide's coordinates and must not be used for paired
            patches.
        imgs_ordered (bool):
            Tell VALIS the slides are already in order. Default ``False``.
            Matters only for stacks of three or more slides.
        check_for_reflections (bool):
            Also try mirrored versions of the moving slide. Default ``False``.
            Enable it when a section may have been mounted upside down; feature
            matching then takes several times longer.
        non_rigid_registrar_cls (class or None):
            VALIS non-rigid registrar class (the class itself, not its name).
            ``None`` (default) uses ``OpticalFlowWarper``. Ignored with
            ``transforms="rigid"``.
        micro_rigid_registrar_cls (class or None):
            VALIS class that refines the rigid transform on high-resolution
            tiles. ``None`` (default) skips that step.
        micro_rigid_registrar_params (dict):
            Arguments for that class. Default empty.
        run_register_micro (bool):
            Run a second non-rigid pass at ``register_micro_dim_px``. Default
            ``False``. Improves cell-level detail at a large cost in time and
            memory. Skipped with ``transforms="rigid"``.
        register_micro_dim_px (int):
            Image size of the second pass. Default 4096. It must be larger than
            ``max_non_rigid_reg_dim_px``, otherwise the pass is skipped with a
            warning.
        feature_detector (str or None):
            Detector that finds matching points: ``"disk"`` (default),
            ``"dedode"``, ``"superpoint"``, ``"brisk"``, ``"kaze"``,
            ``"akaze"``, ``"daisy"``, ``"latch"``, ``"boost"``, ``"vgg"``,
            ``"censure_vgg"`` or a class name in
            ``valis.feature_detectors``. ``None`` uses VALIS's default matcher.
            The first three are neural networks and suit different stains
            better.
        num_features (int):
            Points kept per slide. Default 2000. Used by ``"disk"`` and
            ``"dedode"`` only. More can help sparse tissue but takes longer.
        rgb_features (bool):
            Detect on color instead of gray images. Default ``False``. Used by
            ``"disk"`` and ``"dedode"`` only.
        matcher (str):
            How points are matched. ``"auto"`` (default) picks LightGlue for
            DISK and DeDoDe, SuperGlue for SuperPoint and descriptor matching
            for the rest. Or name one: ``"lightglue"``, ``"superglue"``,
            ``"descriptor"``, or a class name in ``valis.feature_matcher``.
            ``"default"`` uses VALIS's default detector and matcher.
        feature_detector_kwargs (dict):
            Extra arguments for the detector class. Default empty. They win over
            ``num_features`` and ``rgb_features``.
        matcher_kwargs (dict):
            Extra arguments for the matcher class, for example
            ``{"ransac_thresh": 7}``. Default empty.
        sorting_feature_detector (str or None):
            Detector for VALIS's first look at the slides, which sets their
            starting order and orientation. ``None`` (default) uses VALIS's
            default, or ``"vgg"`` when ``sorting_matcher`` is set. Try
            ``"brisk"`` when slides are rotated by a large angle.
        sorting_matcher (str or None):
            Matcher for that step, named as in ``matcher``. ``None`` (default)
            means ``"auto"`` when ``sorting_feature_detector`` is set.
        sorting_feature_detector_kwargs (dict):
            Extra arguments for the sorting detector. Default empty.
        sorting_matcher_kwargs (dict):
            Extra arguments for the sorting matcher. Default empty.
        max_acceptable_error_um (float or None):
            Largest accepted registration error in micrometres: the median
            distance between matched points after registration. A pair above it
            is not exported; a folder run lists it in ``summary["failed"]``, a
            two-slide run raises ``RuntimeError``. ``None`` (default) sets no
            limit.
        keep_diagnostics (bool):
            Keep the intermediate files of either backend in ``<case>/valis/``
            or ``<case>/tia/``. Default ``True``. ``False``
            deletes that folder once the pair is done.
        valis_kwargs (dict):
            Arguments passed as they are to ``valis.registration.Valis``. They
            win over every other field here. Default empty.
        processor_dict (dict or None):
            Preprocessing per slide, passed to ``Valis.register``. ``None``
            (default) uses VALIS's own.

    Examples:
        >>> cfg = ValisOptions(max_acceptable_error_um=50, num_features=4000)

        Refine at higher resolution:

        >>> cfg = ValisOptions(run_register_micro=True, register_micro_dim_px=4096)

        Handle strongly rotated slides:

        >>> cfg = ValisOptions(sorting_feature_detector="brisk", sorting_matcher="descriptor")

    """

    max_processed_image_dim_px: int = 512
    max_non_rigid_reg_dim_px: int = 2048
    max_image_dim_px: int = 1024
    thumbnail_size: int = 512

    align_to_reference: bool = True
    norm_method: Optional[str] = "img_stats"
    crop: Optional[str] = "reference"
    imgs_ordered: bool = False
    check_for_reflections: bool = False

    non_rigid_registrar_cls: Optional[object] = field(default=None, metadata=ADVANCED)

    micro_rigid_registrar_cls: Optional[object] = field(default=None, metadata=ADVANCED)
    micro_rigid_registrar_params: dict = field(default_factory=dict, metadata=ADVANCED)
    run_register_micro: bool = False
    register_micro_dim_px: int = 4096

    feature_detector: Optional[str] = "disk"

    num_features: int = 2000
    rgb_features: bool = False

    matcher: str = "auto"
    feature_detector_kwargs: dict = field(default_factory=dict, metadata=ADVANCED)
    matcher_kwargs: dict = field(default_factory=dict, metadata=ADVANCED)

    sorting_feature_detector: Optional[str] = None
    sorting_matcher: Optional[str] = None

    sorting_feature_detector_kwargs: dict = field(default_factory=dict, metadata=ADVANCED)
    sorting_matcher_kwargs: dict = field(default_factory=dict, metadata=ADVANCED)

    max_acceptable_error_um: Optional[float] = None

    keep_diagnostics: bool = True
    valis_kwargs: dict = field(default_factory=dict, metadata=ADVANCED)
    processor_dict: Optional[dict] = field(default=None, metadata=ADVANCED)


@dataclass
class TiaOptions(BaseConfig):
    """Settings for the TIAToolbox backend (``backend="tia"``).

    Follows TIAToolbox's registration notebook: both thumbnails become
    contrast-stretched gray images with matched histograms, the
    ``unet_tissue_mask_tsef`` model finds the tissue, a rotation search
    (``prealignment``) gives the rigid transform, and deep-feature registration
    (DFBR, VGG16) refines it to an affine one unless ``transforms="rigid"``.

    The tissue model is downloaded on first use, and DFBR downloads about
    528 MB of VGG16 weights on its first run.

    Args:
        thumb_size (int):
            Longest side of the thumbnails in pixels. Default 1024, near the
            notebook's scale for a 40x biopsy. The tissue model expects tissue
            at about that scale, so large changes can spoil its masks.
        dice_overlap (float):
            Overlap (Dice, 0 to 1) the tissue masks must reach in the rotation
            search. Default 0.5. Lower it when the two sections differ much in
            shape.
        rotation_step (int):
            Step of the rotation search in degrees, 10 to 20. Default 10.
            Smaller is finer and slower.
        min_ncc_threshold (float):
            Lowest accepted score (normalized cross-correlation of the two
            thumbnails inside the tissue, -1 to 1). Default 0.25. A pair below
            it is still exported, but logged as a warning, listed in
            ``summary["low_quality"]`` and marked ``quality_ok=False``. Different
            stains score well below 1 even when aligned.
        device ({"auto", "cpu", "cuda"}):
            Where the tissue model runs. ``"auto"`` (default) uses a CUDA GPU
            when there is one.

    Raises:
        ValueError:
            If a value is outside the range TIAToolbox accepts.

    Examples:
        >>> cfg = TiaOptions(device="cpu", rotation_step=15)

    """

    thumb_size: int = 1024
    dice_overlap: float = 0.5
    rotation_step: int = 10
    min_ncc_threshold: float = 0.25
    device: Literal["auto", "cpu", "cuda"] = "auto"

    def __post_init__(self) -> None:
        """Reject values TIAToolbox would refuse, before any slide is read.

        Raises:
            ValueError:
                If a value is out of range.

        """
        validate_positive(self.thumb_size, name="thumb_size")
        require(
            0 <= self.dice_overlap <= 1,
            f"dice_overlap must be between 0 and 1; got {self.dice_overlap}",
        )
        require(
            10 <= self.rotation_step <= 20,
            f"rotation_step must be between 10 and 20; got {self.rotation_step}",
        )
        require(
            self.device in {"auto", "cpu", "cuda"},
            f"device must be 'auto', 'cpu' or 'cuda'; got {self.device!r}",
        )

    def registrar_settings(self) -> dict:
        """Return the keys the TIAToolbox backend reads from the registrar settings.

        Returns:
            dict:
                Registrar setting name (e.g. ``tia_thumb_size``) mapped to the value
                of the matching option.

        """
        return {
            "tia_thumb_size": self.thumb_size,
            "tia_dice_overlap": self.dice_overlap,
            "tia_rotation_step": self.rotation_step,
            "tia_min_ncc_threshold": self.min_ncc_threshold,
            "tia_device": self.device,
        }


__all__ = [
    "AlignConfig",
    "TiaOptions",
    "ValisOptions",
]
