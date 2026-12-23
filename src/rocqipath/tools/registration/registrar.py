"""Register one slide pair and work with the result.

`WSIRegistrar` opens a reference and a moving slide, runs one registration
backend and then offers the operations that need the transform: export of the
aligned slide and mapping of coordinates. `rocqipath.align`
uses one registrar per pair.

    registrar = WSIRegistrar(he_path, ihc_path, AlignConfig(), output_dir="out")
    try:
        registrar.register_slides("valis")
        registrar.quality            # score, metric, threshold and verdict
        registrar.save_aligned_wsi(level=0)
    finally:
        registrar.close()

The methods live in separate modules (`valis`, `tia_backend`, `export`, `quality`, `grid_patches`) and are attached to the class here.

Magnification: each slide's level-0 magnification comes from, in order, the
``*_source_magnification`` setting, the scanner's objective power, the RocqiPath
manifest beside the file, and the recorded pixel size (10 um/px is 1x).

Folders: outputs go to ``<output_dir>/alignment/<case>/``, intermediate files
of a backend to its ``valis/`` or ``tia/`` subfolder.

"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple, Union

try:
    import openslide  # type: ignore

    HAS_OPENSLIDE = True
except (ImportError, OSError):
    openslide = None  # type: ignore[assignment]
    HAS_OPENSLIDE = False

from rocqipath._internal.geometry import transform_coords
from rocqipath._internal.logging import logger
from rocqipath.io.magnification import (
    MagnificationPlan,
    build_magnification_plan,
)
from rocqipath.io.output import OutputLayout
from rocqipath.io.slide import slide_magnification
from rocqipath.tools.registration.config import TRANSFORM_MODES, AlignConfig, ValisOptions
from rocqipath.tools.registration.export import (
    _affine_for_level,
    _save_affine_streamed,
    save_aligned_wsi,
)
from rocqipath.tools.registration.grid_patches import generate_grid_map
from rocqipath.tools.registration.quality import _check_registration_quality, _save_valis_overlay
from rocqipath.tools.registration.tia_backend import _register_tia
from rocqipath.tools.registration.valis import _register_valis

__all__ = ["WSIRegistrar", "registrar_settings"]


def registrar_settings(
    config: AlignConfig, output_dir: Union[str, Path], item_name: Optional[str] = None
) -> dict:
    """Translate an `AlignConfig` into the flat settings a registrar reads.

    Args:
        config (AlignConfig):
            Alignment settings.
        output_dir (str or pathlib.Path):
            Output root; the case folder is ``<output_dir>/alignment/<item_name>``.
        item_name (str, optional):
            Case folder name. Defaults to the reference slide's name.

    Returns:
        dict:
            Keys consumed by the registrar, its export and QC helpers.

    """
    settings = {
        "grid_density": config.grid_density,
        "base_output_dir": str(output_dir),
        "target_magnification": config.target_magnification,
        "reference_source_magnification": config.reference_source_magnification,
        "moving_source_magnification": config.moving_source_magnification,
        "max_physical_field_ratio": config.max_physical_field_ratio,
        "transforms": config.transforms,
        "keep_valis_diagnostics": config.valis.keep_diagnostics,
        **config.tia.registrar_settings(),
    }
    if item_name is not None:
        settings["output_item_name"] = item_name
    return settings


#: Objective powers a scanner is plausibly reporting. Used to snap a magnification
#: derived from measured um/px onto its nominal value.
STANDARD_OBJECTIVES = (1.0, 2.0, 2.5, 4.0, 5.0, 10.0, 20.0, 40.0, 60.0, 100.0)

#: Relative distance within which a derived magnification is snapped.
OBJECTIVE_SNAP_TOLERANCE = 0.05
#: Real microscopy pixel sizes in um/px; anything outside is an uncalibrated tag.
MPP_PLAUSIBLE_RANGE = (0.05, 20.0)


def magnification_fallback(properties: Mapping[str, Any]) -> Optional[float]:
    """Work out the level-0 magnification of a slide that states no objective.

    Generic pyramidal TIFFs carry no objective power but often a pixel size.
    10 um/px is taken as 1x (20x is 0.5 um/px), and a result within 5 % of a
    standard objective is snapped to it, so 0.5031 um/px gives 20x.

    Args:
        properties (Mapping[str, Any]):
            ``OpenSlide.properties``.

    Returns:
        float or None:
            Magnification, or ``None`` when the slide records no plausible pixel
            size (0.05 to 20 um/px).

    """
    for key in ("openslide.mpp-x", "openslide.mpp-y"):
        raw = properties.get(key)
        try:
            mpp = float(raw)
        except (TypeError, ValueError):
            continue
        if not MPP_PLAUSIBLE_RANGE[0] <= mpp <= MPP_PLAUSIBLE_RANGE[1]:
            logger.warning(
                f"[ZOOM] Ignoring {key}={mpp:g} um/px: outside the plausible "
                f"{MPP_PLAUSIBLE_RANGE[0]:g}-{MPP_PLAUSIBLE_RANGE[1]:g} um/px range "
                "(uncalibrated resolution tag). Set reference_source_magnification / "
                "moving_source_magnification if the slide has no objective-power."
            )
            continue

        derived = 10.0 / mpp

        # A measured 0.5031 um/px gives 19.88x, which a 20x target would exceed.
        nearest = min(STANDARD_OBJECTIVES, key=lambda s: abs(s - derived) / s)
        if abs(nearest - derived) / nearest <= OBJECTIVE_SNAP_TOLERANCE:
            logger.info(
                f"[ZOOM] No objective-power; derived {derived:.3f}x from "
                f"{key}={mpp:.4f} um/px -> snapped to {nearest:g}x"
            )
            return nearest

        logger.warning(
            f"[ZOOM] No objective-power; derived {derived:.3f}x from "
            f"{key}={mpp:.4f} um/px, which is not within "
            f"{OBJECTIVE_SNAP_TOLERANCE:.0%} of a standard objective. Using it "
            f"as-is; set the source magnification explicitly if this is wrong."
        )
        return derived
    return None


class WSIRegistrar:
    """Register one moving slide onto a reference slide and export the result.

    Both slides are opened on construction, so a missing or unreadable file
    fails there. Call `close` when done.

    Args:
        path_ref (str):
            Reference (fixed) slide, typically H&E.
        path_tgt (str or None):
            Moving slide, typically IHC. ``None`` opens the reference alone, for
            `generate_grid_map`.
        config (AlignConfig or dict, optional):
            Settings; default ``AlignConfig()``. A dict holds registrar settings
            as returned by `registrar_settings`; missing keys take the
            `AlignConfig` defaults. The backend is chosen by `register_slides`,
            not by ``config.backend``.
        valis_cfg (ValisOptions, optional):
            Overrides ``config.valis``.
        output_dir (str or pathlib.Path, optional):
            Output root; default the current folder. Ignored when a dict config
            has ``base_output_dir``.

    Attributes:
        method (str or None):
            Backend that ran: ``"valis"`` or ``"tia"``.
        registration_ok (bool):
            ``False`` before registration and when the score misses its limit.
        quality (dict):
            ``quality_score``, ``quality_metric``, ``quality_threshold`` and
            ``quality_ok`` (see `rocqipath.tools.registration.quality`).
        output_dir (str):
            Case folder.
        temp_dir (str or None):
            Work folder of the backend that ran.
        slide_ref (openslide.OpenSlide):
            Open reference slide.
        slide_tgt (openslide.OpenSlide or None):
            Open moving slide.
        w (int):
            Reference level-0 width in pixels.
        h (int):
            Reference level-0 height in pixels.
        ref_magnification_plan (MagnificationPlan):
            Read plan of the reference slide.
        tgt_magnification_plan (MagnificationPlan or None):
            Read plan of the moving slide.
        thumb_matrix (numpy.ndarray or None):
            TIAToolbox transform, reference to moving thumbnail pixels.
        valis_obj (object or None):
            ``valis.registration.Valis`` after VALIS registration, until `close`.
        registration_error_df (pandas.DataFrame or None):
            VALIS error table.

    Raises:
        ImportError:
            If OpenSlide is not installed.
        ValueError:
            If a slide's magnification is unknown or below
            ``target_magnification``.

    Examples:
        >>> from rocqipath.tools.registration import AlignConfig, WSIRegistrar
        >>> registrar = WSIRegistrar("he.svs", "cd8.svs", AlignConfig(), output_dir="out")  # doctest: +SKIP
        >>> registrar.register_slides(method="valis")  # doctest: +SKIP
        >>> registrar.save_aligned_wsi(level=0)  # doctest: +SKIP
        >>> registrar.close()  # doctest: +SKIP

    """

    _check_registration_quality = _check_registration_quality
    _affine_for_level = _affine_for_level
    _register_tia = _register_tia
    _register_valis = _register_valis
    _save_affine_streamed = _save_affine_streamed
    _save_valis_overlay = _save_valis_overlay
    generate_grid_map = generate_grid_map
    save_aligned_wsi = save_aligned_wsi

    def __init__(
        self,
        path_ref: str,
        path_tgt: Optional[str],
        config: Union[AlignConfig, dict, None] = None,
        valis_cfg: Optional[ValisOptions] = None,
        *,
        output_dir: Union[str, Path, None] = None,
    ) -> None:
        """Open the slides, resolve magnifications and create the case folder."""
        if config is None:
            config = AlignConfig()
        if isinstance(config, AlignConfig):
            valis_cfg = valis_cfg or config.valis
            config = registrar_settings(config, output_dir or ".")
        else:  # a raw settings dict: defaults come from AlignConfig, never from the backends
            config = {**registrar_settings(AlignConfig(), output_dir or "."), **config}
        self._initialize_state(path_ref, path_tgt, config, valis_cfg)
        try:
            self._open_slides()
            self._initialize_magnification()
            self._initialize_output()
            self._check_physical_field_ratio(config["max_physical_field_ratio"])
        except Exception:
            self.close()
            raise

    def _initialize_state(
        self,
        path_ref: str,
        path_tgt: Optional[str],
        config: dict,
        valis_cfg: Optional[ValisOptions],
    ) -> None:
        """Set paths and empty backend state without opening slides.

        Args:
            path_ref (str):
                Reference slide.
            path_tgt (str or None):
                Moving slide.
            config (dict):
                Complete registrar settings.
            valis_cfg (ValisOptions or None):
                VALIS settings; ``None`` for the defaults.

        """
        self.config = config
        self.valis_cfg = valis_cfg or ValisOptions()
        self.path_ref = os.path.abspath(path_ref)
        self.path_tgt = os.path.abspath(path_tgt) if path_tgt else None
        self.ref_name = os.path.basename(self.path_ref)
        self.tgt_name = os.path.basename(self.path_tgt) if self.path_tgt else None
        self.slide_ref = None
        self.slide_tgt = None
        # The backend's work folder, <case>/<backend>/, is made by register_slides.
        self.temp_dir: Optional[str] = None
        self.method: Optional[str] = None
        self.transforms = "all"
        self.registration_ok = False
        self.quality = dict.fromkeys(
            ("quality_score", "quality_metric", "quality_threshold", "quality_ok")
        )
        self.valis_obj: Optional[object] = None
        self._slide_ref_valis = None
        self._slide_tgt_valis = None
        self.registration_error_df = None
        self.thumb_matrix = None
        self.ref_thumb_scale_x: Optional[float] = None
        self.ref_thumb_scale_y: Optional[float] = None
        self.tgt_thumb_scale_x: Optional[float] = None
        self.tgt_thumb_scale_y: Optional[float] = None

    def _open_slides(self) -> None:
        """Open the reference and, when given, the moving slide."""
        if not HAS_OPENSLIDE:
            raise ImportError(
                "OpenSlide is required for registration. Install 'rocqipath[valis]' "
                "or 'rocqipath[tia]'."
            )
        logger.info(f"[LOADING] Ref : {os.path.basename(self.path_ref)}")
        self.slide_ref = openslide.OpenSlide(self.path_ref)
        self.w, self.h = self.slide_ref.dimensions

        if self.path_tgt:
            logger.info(f"[LOADING] Tgt : {os.path.basename(self.path_tgt)}")
            self.slide_tgt = openslide.OpenSlide(self.path_tgt)
        else:
            logger.info("[LOADING] No moving slide: reference-only mode.")

    def _magnification_plan(
        self, slide: Any, path: str, explicit: Optional[float]
    ) -> Tuple[MagnificationPlan, str]:
        """Return a slide's read plan at the target magnification.

        Args:
            slide (openslide.OpenSlide):
                Slide to plan for.
            path (str):
                Its file; a RocqiPath manifest beside it can give the magnification.
            explicit (float or None):
                Level-0 magnification from the settings; wins over the metadata.

        Returns:
            tuple:
                ``(plan, source)`` where ``source`` names where the level-0
                magnification came from.

        """
        try:
            base, source = slide_magnification(path, slide.properties, explicit)
        except ValueError:
            base, source = magnification_fallback(slide.properties), "pixel size"
            if base is None:
                raise
        plan = build_magnification_plan(
            base, float(self.config["target_magnification"]), slide.level_downsamples
        )
        return plan, source

    def _initialize_magnification(self) -> None:
        """Resolve the magnification of each slide independently."""
        self.ref_magnification_plan, source = self._magnification_plan(
            self.slide_ref, self.path_ref, self.config["reference_source_magnification"]
        )
        logger.info(f"[ZOOM] Ref={self.ref_magnification_plan.base_magnification:g}x ({source})")
        self.target_w, self.target_h = self.ref_magnification_plan.target_dimensions(
            self.slide_ref.dimensions
        )
        self.tgt_magnification_plan: Optional[MagnificationPlan] = None
        if self.slide_tgt is not None:
            self.tgt_magnification_plan, source = self._magnification_plan(
                self.slide_tgt, self.path_tgt, self.config["moving_source_magnification"]
            )
            logger.info(f"[ZOOM] Tgt={self.tgt_magnification_plan.base_magnification:g}x ({source})")

    def _initialize_output(self) -> None:
        """Create the case folder."""
        item_name = self.config.get("output_item_name", os.path.splitext(self.ref_name)[0])
        self.output_dir = str(
            OutputLayout(self.config["base_output_dir"]).item_dir("alignment", item_name)
        )

    def _check_physical_field_ratio(self, max_ratio: Optional[float]) -> None:
        """Warn when the two slides cover very different physical areas.

        Args:
            max_ratio (float or None):
                Largest accepted ratio between the slides' widths or heights at
                the target magnification; ``None`` only logs the ratio.

        """
        if self.tgt_magnification_plan is None:
            return

        tgt_w, tgt_h = self.tgt_magnification_plan.target_dimensions(self.slide_tgt.dimensions)
        ratios = [
            max(self.target_w, tgt_w) / max(1, min(self.target_w, tgt_w)),
            max(self.target_h, tgt_h) / max(1, min(self.target_h, tgt_h)),
        ]
        worst = max(ratios)
        logger.info(
            f"[ZOOM] Physical target canvases: reference={self.target_w}x{self.target_h}, "
            f"moving={tgt_w}x{tgt_h}, max ratio={worst:.3f}"
        )
        if max_ratio is not None and worst > float(max_ratio):
            logger.warning(
                f"[FIELD WARN] Reference/moving physical field ratio "
                f"{worst:.3f} exceeds "
                f"max_physical_field_ratio={float(max_ratio):g}. "
                f"The slides may cover different physical areas, but "
                f"registration will continue."
            )

    def register_slides(self, method: str = "valis") -> None:
        """Align the moving slide to the reference slide.

        Afterwards ``quality`` and ``registration_ok`` say how well it went. A
        low score does not raise, so check them before trusting the result.

        Args:
            method (str):
                ``"valis"`` (default) or ``"tia"``; see
                `rocqipath.tools.registration` for how they differ.

        Raises:
            ValueError:
                If ``method`` or the ``transforms`` setting is unknown.
            ImportError:
                If the backend's package is not installed.
            RegistrationError:
                If the backend's package is installed but broken.
            RuntimeError:
                If the slides cannot be registered, or the VALIS error exceeds
                ``max_acceptable_error_um``.

        """
        transforms = str(self.config.get("transforms", "all")).lower()
        if transforms not in TRANSFORM_MODES:
            raise ValueError(
                f"transforms must be 'all' or 'rigid'; got {self.config.get('transforms')!r}"
            )
        backends = {"valis": self._register_valis, "tia": self._register_tia}
        if method.lower() not in backends:
            raise ValueError(f"method must be 'valis' or 'tia'; got {method!r}")
        self.transforms = transforms
        self.method = method.lower()
        self.temp_dir = os.path.join(self.output_dir, self.method)
        os.makedirs(self.temp_dir, exist_ok=True)
        backends[self.method]()

    def close(self) -> None:
        """Close both slides and release what the backend still holds.

        VALIS keeps large images and warp fields in memory; they are dropped
        here, so export and coordinate mapping are not possible afterwards. The
        backend's work folder is deleted when ``valis__keep_diagnostics`` is
        ``False`` or it is empty. Calling this twice is harmless.

        """
        for slide in (self.slide_ref, self.slide_tgt):
            if slide is not None:
                slide.close()
        self.valis_obj = self._slide_ref_valis = self._slide_tgt_valis = None
        if self.temp_dir and os.path.isdir(self.temp_dir):
            if not self.config["keep_valis_diagnostics"]:
                shutil.rmtree(self.temp_dir, ignore_errors=True)
            elif not os.listdir(self.temp_dir):
                os.rmdir(self.temp_dir)

    def _transform_coords(self, x: int, y: int) -> Tuple[Optional[int], Optional[int]]:
        """Map a level-0 reference position to the moving slide.

        Args:
            x (int):
                Column in the reference slide.
            y (int):
                Row in the reference slide.

        Returns:
            tuple:
                ``(x, y)`` in level-0 moving pixels, or ``(None, None)`` when no
                transform is available.

        """
        return transform_coords(self, x, y)
