"""VALIS registration backend: rigid plus non-rigid whole-slide alignment.

VALIS matches image features between the two slides, fits a rigid transform
and then warps the moving slide locally, so it follows stretched, folded or
compressed tissue that a single global transform cannot.

Steps, run by `_register_valis`:

1. Import VALIS. This happens here and nowhere else, because the import takes
   several seconds, downloads network weights and fails outright on a broken
   installation; none of that may touch the other backends.
2. Build the feature detector and matcher named in the settings.
3. Register: rigid, then non-rigid, then (optionally) a second non-rigid pass
   at higher resolution.
4. Save QC pictures and record the registration error in micrometres.

Files written: ``valis_registration_*.png`` and
``valis_registration_summary.csv`` in the case folder; VALIS's own results in
its ``valis/`` work folder.

References:
    Gatenbee, C. D. et al. "Virtual alignment of pathology image series for
    multi-gigapixel whole slide images." Nature Communications 14, 4502, 2023.

"""

from __future__ import annotations

import os
import re
from types import SimpleNamespace
from typing import Any, Optional

from rocqipath._internal.logging import logger
from rocqipath.utils.exceptions import DependencyError, RegistrationError

__all__ = ["build_matcher"]


def _load_valis() -> SimpleNamespace:
    """Import the VALIS modules this backend uses.

    Returns:
        types.SimpleNamespace:
            ``registration``, ``feature_detectors``, ``feature_matcher`` and
            ``OpticalFlowWarper``.

    Raises:
        DependencyError:
            If VALIS is not installed.
        RegistrationError:
            If VALIS is installed but fails while being imported, for example
            because its network weights cannot be loaded.

    """
    try:
        from valis import feature_detectors, feature_matcher, registration
        from valis.non_rigid_registrars import OpticalFlowWarper
    except Exception as exc:
        alternatives = "use backend='tia'"
        if isinstance(exc, ModuleNotFoundError) and exc.name == "valis":
            raise DependencyError(
                "valis", f'pip install "rocqipath[valis]", or {alternatives}'
            ) from exc
        raise RegistrationError(
            f"VALIS is installed but importing it failed: {type(exc).__name__}: {exc}. "
            f"Fix that installation, or {alternatives}."
        ) from exc
    return SimpleNamespace(
        registration=registration,
        feature_detectors=feature_detectors,
        feature_matcher=feature_matcher,
        OpticalFlowWarper=OpticalFlowWarper,
    )


_FEATURE_DETECTOR_ALIASES = {
    "disk": "DiskFD",
    "dedode": "DeDoDeFD",
    "superpoint": "SuperPointFD",
    "brisk": "BriskFD",
    "kaze": "KazeFD",
    "akaze": "AkazeFD",
    "daisy": "DaisyFD",
    "latch": "LatchFD",
    "boost": "BoostFD",
    "vgg": "VggFD",
    "censure_vgg": "CensureVggFD",
}

_MATCHER_ALIASES = {
    "lightglue": "LightGlueMatcher",
    "superglue": "SuperGlueMatcher",
    "descriptor": "Matcher",
    "generic": "Matcher",
}


def build_feature_detector(
    valis: SimpleNamespace,
    detector_name: str,
    *,
    num_features: int = 2000,
    rgb: bool = False,
    detector_kwargs: Optional[dict] = None,
) -> Any:
    """Create a VALIS feature detector from its short or class name.

    Args:
        valis (types.SimpleNamespace):
            Modules from `_load_valis`.
        detector_name (str):
            Short name such as ``"disk"``, or a class name in
            ``valis.feature_detectors``.
        num_features (int):
            Features to keep. Only DISK and DeDoDe use it.
        rgb (bool):
            Detect on color instead of gray. Only DISK and DeDoDe use it.
        detector_kwargs (dict, optional):
            Extra arguments for the detector class; they win over the two above.

    Returns:
        object:
            The detector.

    Raises:
        ValueError:
            If VALIS has no such detector.

    """
    module = valis.feature_detectors
    class_name = _FEATURE_DETECTOR_ALIASES.get(detector_name.lower(), detector_name)
    detector_cls = getattr(module, class_name, None)
    if detector_cls is None:
        raise ValueError(
            f"Unknown VALIS feature detector {detector_name!r}. "
            f"No class named {class_name!r} exists in valis.feature_detectors."
        )
    kwargs = dict(detector_kwargs or {})
    if class_name == "SuperPointFD":

        class _SuperPointFDCompat(detector_cls):
            """SuperPoint without the mask argument its base method rejects."""

            def _detect_and_compute(self, image, mask=None):
                """Detect features, ignoring ``mask``."""
                return super()._detect_and_compute(image)

        detector_cls = _SuperPointFDCompat
    elif issubclass(detector_cls, module.KorniaFD):
        kwargs = {"num_features": int(num_features), "rgb": bool(rgb), **kwargs}
    return detector_cls(**kwargs)


def build_matcher(
    valis: SimpleNamespace,
    detector_name: Optional[str] = "disk",
    matcher_name: Optional[str] = "auto",
    *,
    num_features: int = 2000,
    rgb: bool = False,
    detector_kwargs: Optional[dict] = None,
    matcher_kwargs: Optional[dict] = None,
) -> Any:
    """Create a VALIS feature matcher together with its detector.

    Args:
        valis (types.SimpleNamespace):
            Modules from `_load_valis`.
        detector_name (str or None):
            Detector name (see `build_feature_detector`).
        matcher_name (str or None):
            ``"auto"`` picks LightGlue for DISK and DeDoDe, SuperGlue for
            SuperPoint and descriptor matching for the rest. Otherwise a short
            name (``"lightglue"``, ``"superglue"``, ``"descriptor"``) or a class
            name in ``valis.feature_matcher``.
        num_features (int):
            Features to keep.
        rgb (bool):
            Detect on color instead of gray.
        detector_kwargs (dict, optional):
            Extra arguments for the detector class.
        matcher_kwargs (dict, optional):
            Extra arguments for the matcher class.

    Returns:
        object or None:
            The matcher, or ``None`` to let VALIS use its own default: when
            there is no detector name, or ``matcher_name`` is ``None``,
            ``"default"`` or ``"valis_default"``.

    Raises:
        ValueError:
            If VALIS has no such detector or matcher, or LightGlue is asked for
            with a detector it does not support.

    """
    requested = matcher_name.lower() if matcher_name else None
    if not detector_name or requested in {None, "default", "valis_default"}:
        return None
    detector = build_feature_detector(
        valis, detector_name, num_features=num_features, rgb=rgb, detector_kwargs=detector_kwargs
    )
    detectors = valis.feature_detectors
    if requested == "auto":
        if isinstance(detector, detectors.KorniaFD):
            requested = "lightglue"
        elif isinstance(detector, detectors.SuperPointFD):
            requested = "superglue"
        else:
            requested = "descriptor"

    class_name = _MATCHER_ALIASES.get(requested, matcher_name)
    matcher_cls = getattr(valis.feature_matcher, class_name, None)
    if matcher_cls is None:
        raise ValueError(
            f"Unknown VALIS matcher {matcher_name!r}. "
            f"No class named {class_name!r} exists in valis.feature_matcher."
        )
    if class_name == "LightGlueMatcher" and not isinstance(detector, detectors.KorniaFD):
        raise ValueError(
            "LightGlue works only with the 'disk' and 'dedode' feature detectors. "
            "Choose one of them, or matcher='auto'."
        )
    return matcher_cls(feature_detector=detector, **(matcher_kwargs or {}))


def _register_valis(self) -> None:
    """Register the pair with VALIS and store the result.

    Sets ``valis_obj``, the two per-slide VALIS objects used for coordinates
    and export, ``registration_error_df``, ``quality`` and
    ``registration_ok``. Settings are documented on
    `rocqipath.tools.registration.config.ValisOptions`.

    Raises:
        DependencyError:
            If VALIS is not installed.
        RegistrationError:
            If VALIS cannot be imported, or if both slides have the same file
            name, which makes VALIS register the reference with itself.
        RuntimeError:
            If VALIS returns no registration, or the error exceeds
            ``max_acceptable_error_um``.

    """
    names = [
        re.sub(r"(\.ome)?\.[^.]+$", "", os.path.basename(path), flags=re.IGNORECASE)
        for path in (self.path_ref, self.path_tgt)
    ]
    if names[0] == names[1]:
        # VALIS keys its slide readers by file name, so it would open the reference twice.
        raise RegistrationError(
            f"VALIS cannot tell {self.path_ref} and {self.path_tgt} apart: both are named "
            f"{names[0]!r}. Rename one of the files, or use backend='tia'."
        )
    valis = _load_valis()
    cfg = self.valis_cfg
    rigid_only = self.transforms == "rigid"

    settings = dict(
        src_dir=os.path.dirname(self.path_ref),  # its name becomes the results folder name
        dst_dir=self.temp_dir,
        img_list=[self.path_ref, self.path_tgt],
        reference_img_f=self.path_ref,
        align_to_reference=cfg.align_to_reference,
        max_image_dim_px=cfg.max_image_dim_px,
        max_processed_image_dim_px=cfg.max_processed_image_dim_px,
        max_non_rigid_registration_dim_px=cfg.max_non_rigid_reg_dim_px,
        thumbnail_size=cfg.thumbnail_size,
        non_rigid_registrar_cls=cfg.non_rigid_registrar_cls or valis.OpticalFlowWarper,
        micro_rigid_registrar_cls=cfg.micro_rigid_registrar_cls,
        micro_rigid_registrar_params=cfg.micro_rigid_registrar_params,
        imgs_ordered=cfg.imgs_ordered,
        crop=cfg.crop,
        check_for_reflections=cfg.check_for_reflections,
    )
    if cfg.norm_method is not None:
        settings["norm_method"] = cfg.norm_method

    matcher = build_matcher(
        valis,
        cfg.feature_detector,
        cfg.matcher,
        num_features=cfg.num_features,
        rgb=cfg.rgb_features,
        detector_kwargs=cfg.feature_detector_kwargs,
        matcher_kwargs=cfg.matcher_kwargs,
    )
    if matcher is not None:
        settings["matcher"] = matcher
    if cfg.sorting_feature_detector is not None or cfg.sorting_matcher is not None:
        sorting_matcher = build_matcher(
            valis,
            cfg.sorting_feature_detector or "vgg",
            cfg.sorting_matcher or "auto",
            num_features=cfg.num_features,
            detector_kwargs=cfg.sorting_feature_detector_kwargs,
            matcher_kwargs=cfg.sorting_matcher_kwargs,
        )
        if sorting_matcher is not None:
            settings["matcher_for_sorting"] = sorting_matcher

    settings.update(cfg.valis_kwargs)  # last, so the user's values win
    if rigid_only:
        settings["non_rigid_registrar_cls"] = None  # makes VALIS stop after the rigid stage

    logger.info(f"[VALIS] Registering (transforms={self.transforms!r}) with settings:")
    for name, value in settings.items():
        logger.info(f"        {name} = {value}")
    self.valis_obj = valis.registration.Valis(**settings)
    if rigid_only:
        # VALIS 1.2 clears this dict at the end but only creates it for non-rigid runs.
        self.valis_obj.non_rigid_reg_kwargs = {}
    rigid_registrar, _, error_df = self.valis_obj.register(processor_dict=cfg.processor_dict)
    if not rigid_registrar:
        raise RuntimeError(
            f"VALIS could not register {self.tgt_name} onto {self.ref_name}. "
            "Its own traceback is printed above."
        )

    if cfg.run_register_micro and rigid_only:
        logger.info("[VALIS] transforms='rigid': micro pass skipped")
    elif cfg.run_register_micro and cfg.register_micro_dim_px <= cfg.max_non_rigid_reg_dim_px:
        logger.warning(
            f"[VALIS] Micro pass skipped: register_micro_dim_px ({cfg.register_micro_dim_px}) "
            f"must be larger than max_non_rigid_reg_dim_px ({cfg.max_non_rigid_reg_dim_px})."
        )
    elif cfg.run_register_micro:
        logger.info(f"[VALIS] Micro pass at {cfg.register_micro_dim_px} px")
        _, error_df = self.valis_obj.register_micro(
            max_non_rigid_registration_dim_px=cfg.register_micro_dim_px,
            processor_dict=cfg.processor_dict,
        )

    self.registration_error_df = error_df
    self._slide_ref_valis = self.valis_obj.get_slide(self.path_ref)
    self._slide_tgt_valis = self.valis_obj.get_slide(self.path_tgt)
    self._save_valis_overlay()
    self._check_registration_quality(error_df)
