"""TIAToolbox registration backend (``backend="tia"``).

Follows TIAToolbox's WSI registration notebook (``10-wsi-registration``):
contrast-stretched, histogram-matched grayscale thumbnails; tissue masks from
the ``unet_tissue_mask_tsef`` model, post-processed to the largest object;
rotation-search ``prealignment``; then deep-feature registration (DFBR).

Steps, run by `_register_tia`:

1. Read thumbnails of both slides at the same physical pixel size.
2. Segment tissue in both with the U-Net and keep the largest piece.
3. Search rotations and shifts for the best tissue overlap (rigid).
4. Unless ``transforms="rigid"``, refine with matched deep features (affine).
5. Score the match (NCC) and compare it with ``tia__min_ncc_threshold``.

Coordinates: ``thumb_matrix`` maps reference-thumbnail pixels to
moving-thumbnail pixels, both ``(x, y)``. ``ref_thumb_scale_x/y`` and
``tgt_thumb_scale_x/y`` are level-0 pixels per thumbnail pixel. Together they
give any level-0 to level-0 mapping, for export and patches. One transform
serves the whole slide, so local tissue deformation is not corrected; use the
VALIS backend for that.

Files written: ``tia_registration_overlay.png`` in the case folder; thumbnails
and tissue masks in its ``tia/`` work folder.

References:
    Awan, R. et al. "Deep feature based cross-slide registration."
    Computerized Medical Imaging and Graphics 104, 2023.

"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from rocqipath._internal.logging import logger
from rocqipath.io.magnification import slide_mpp
from rocqipath.tools.registration.quality import record_quality
from rocqipath.tools.tissue.semantic import _resolve_device
from rocqipath.utils.exceptions import DependencyError, RegistrationError

WHITE = (255, 255, 255)

# Tissue-mask recipe, exactly as in the TIAToolbox notebook.
TISSUE_MODEL = "unet_tissue_mask_tsef"
TISSUE_LABEL = 2
SEGMENTOR_INIT = {"model": TISSUE_MODEL, "num_workers": 0, "batch_size": 4}
SEGMENTOR_RUN = {
    "patch_mode": False,
    "resolution": 1.0,
    "units": "baseline",
    "patch_input_shape": (1024, 1024),
    "patch_output_shape": (512, 512),
    "stride_shape": (512, 512),
    "auto_get_mask": False,
}


def _load_tia() -> SimpleNamespace:
    """Import the TIAToolbox pieces this backend uses.

    Called only when the backend runs, so a missing or broken TIAToolbox does
    not affect the VALIS backend.

    Returns:
        types.SimpleNamespace:
            The TIAToolbox functions and classes, plus ``zarr``.

    Raises:
        DependencyError:
            If TIAToolbox or one of its native libraries is missing.
        RegistrationError:
            If TIAToolbox is installed but fails while being imported.

    """
    try:
        import zarr
        from tiatoolbox.models.engine.semantic_segmentor import SemanticSegmentor
        from tiatoolbox.tools.registration.wsi_registration import (
            DFBRegister,
            match_histograms,
            prealignment,
        )
    except (ImportError, OSError) as exc:
        raise DependencyError("tiatoolbox", 'pip install "rocqipath[tia]"') from exc
    except Exception as exc:
        raise RegistrationError(
            f"TIAToolbox is installed but importing it failed: {type(exc).__name__}: {exc}. "
            "Fix that installation, or use backend='valis'."
        ) from exc
    return SimpleNamespace(
        prealignment=prealignment,
        DFBRegister=DFBRegister,
        match_histograms=match_histograms,
        SemanticSegmentor=SemanticSegmentor,
        zarr=zarr,
    )


def _preprocess_image(rgb: np.ndarray) -> np.ndarray:
    """Grayscale with a 0.5-99.5 percentile contrast stretch, as the notebook does.

    Args:
        rgb (np.ndarray):
            RGB thumbnail.

    Returns:
        np.ndarray:
            uint8 grayscale image.

    """
    from skimage import color, exposure

    image = color.rgb2gray(rgb)
    image = exposure.rescale_intensity(image, in_range=tuple(np.percentile(image, (0.5, 99.5))))
    return (image * 255).astype(np.uint8)


def _post_process_mask(mask: np.ndarray) -> np.ndarray:
    """Fill holes and keep the largest tissue object, as the notebook does.

    The notebook removes every object no larger than the second-largest area,
    which keeps the objects of maximum area; it crashes when all objects tie.
    Keeping every object of maximum area gives the same result and handles ties.

    Args:
        mask (np.ndarray):
            Boolean tissue mask.

    Returns:
        np.ndarray:
            uint8 mask of 0 and 1.

    """
    from scipy import ndimage

    mask = ndimage.binary_fill_holes(mask, structure=np.ones((3, 3)))
    labels, count = ndimage.label(mask)
    if count > 1:
        areas = np.bincount(labels.ravel())[1:]
        mask = np.isin(labels, np.flatnonzero(areas == areas.max()) + 1)
    return mask.astype(np.uint8)


def _tissue_masks(
    tia: SimpleNamespace,
    fixed_gray: np.ndarray,
    moving_gray: np.ndarray,
    device: str,
    work_dir: str,
) -> tuple[np.ndarray, np.ndarray]:
    """Segment tissue in both thumbnails with TIAToolbox's U-Net, as the notebook does.

    Args:
        tia (SimpleNamespace):
            Modules from `_load_tia`.
        fixed_gray (np.ndarray):
            Preprocessed reference thumbnail (uint8 grayscale).
        moving_gray (np.ndarray):
            Preprocessed moving thumbnail, same shape.
        device (str):
            ``"cpu"`` or ``"cuda"``.
        work_dir (str):
            Backend work folder; receives ``fixed.png``, ``moving.png`` and the
            model output in ``tissue_mask/``.

    Returns:
        tuple[np.ndarray, np.ndarray]:
            uint8 0/1 masks with the thumbnails' height and width.

    """
    work = Path(work_dir)
    paths = [work / "fixed.png", work / "moving.png"]
    for path, gray in zip(paths, (fixed_gray, moving_gray)):
        cv2.imwrite(str(path), _rgb3(gray))
    save_dir = work / "tissue_mask"
    shutil.rmtree(save_dir, ignore_errors=True)  # TIAToolbox refuses an existing save_dir
    segmentor = tia.SemanticSegmentor(**SEGMENTOR_INIT)
    output = segmentor.run(paths, save_dir=save_dir, device=device, **SEGMENTOR_RUN)
    masks = []
    for path, gray in zip(paths, (fixed_gray, moving_gray)):
        prediction = np.squeeze(tia.zarr.open(str(output[path]), mode="r")["predictions"][:])
        mask = _post_process_mask(prediction == TISSUE_LABEL)
        if mask.shape != gray.shape:
            mask = cv2.resize(mask, gray.shape[::-1], interpolation=cv2.INTER_NEAREST)
        masks.append(mask)
    return masks[0], masks[1]


def _rgb3(gray: np.ndarray) -> np.ndarray:
    """Repeat a gray image into three equal channels."""
    return np.repeat(gray[:, :, None], 3, axis=2)


def _moving_px_per_reference_px(self) -> np.ndarray:
    """Return how many level-0 moving pixels span one level-0 reference pixel.

    Uses the slides' recorded pixel sizes when both are plausible, otherwise
    the ratio of their magnifications, so a measured size is never mixed with
    a nominal one.

    Returns:
        numpy.ndarray:
            ``[x, y]`` ratios; 1.0 for two slides from the same scanner.

    """
    sizes, sources = [], []
    for slide, plan in (
        (self.slide_ref, self.ref_magnification_plan),
        (self.slide_tgt, self.tgt_magnification_plan),
    ):
        x, y, source = slide_mpp(slide.properties, plan.base_magnification)
        sizes.append([x, y])
        sources.append(source)
    if sources == ["metadata", "metadata"]:
        return np.divide(*sizes)
    ratio = self.tgt_magnification_plan.base_magnification / self.ref_magnification_plan.base_magnification
    return np.array([ratio, ratio])


def _read_thumbnail_pair(self, thumb_max: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Read thumbnails of both slides at one physical pixel size.

    The slides keep their own proportions; the smaller thumbnail is padded with
    white on the right and bottom so both arrays have the same shape. Slides
    with different canvas sizes or magnifications are therefore compared
    without stretching either one.

    Args:
        self (WSIRegistrar):
            Registrar this function is a method of.
        thumb_max (int):
            Longest reference edge in pixels. It becomes smaller when the
            moving slide is more than twice as long, and slides are never
            enlarged beyond the reference's level 0.

    Returns:
        tuple:
            ``(reference_rgb, moving_rgb, reference_scale, moving_scale)``. The
            scales are ``[x, y]`` level-0 pixels per thumbnail pixel.

    """
    ratio = _moving_px_per_reference_px(self)
    ref_full = np.array(self.slide_ref.dimensions, dtype=float)
    tgt_full = np.array(self.slide_tgt.dimensions, dtype=float)
    # The second term keeps a wrong moving magnification from asking for a huge image.
    longest = max(ref_full.max(), (tgt_full / ratio).max() / 2)
    pixel = max(1.0, longest / thumb_max)  # level-0 reference px per thumbnail px

    images, scales = [], []
    for slide, full, step in (
        (self.slide_ref, ref_full, pixel),
        (self.slide_tgt, tgt_full, pixel * ratio),
    ):
        size = tuple(int(v) for v in np.maximum(1, np.round(full / step)))
        image = np.array(slide.get_thumbnail(size).convert("RGB"))
        if image.shape[1::-1] != size:  # PIL keeps the aspect ratio, so it can be 1 px off
            image = cv2.resize(image, size, interpolation=cv2.INTER_LINEAR)
        images.append(image)
        scales.append(full / size)
    height, width = np.max([image.shape[:2] for image in images], axis=0)
    images = [
        cv2.copyMakeBorder(
            image, 0, height - image.shape[0], 0, width - image.shape[1],
            cv2.BORDER_CONSTANT, value=WHITE,
        )
        for image in images
    ]
    return images[0], images[1], scales[0], scales[1]


def _paired_thumbnails(self, thumb_max: int) -> tuple[np.ndarray, np.ndarray]:
    """Read the registration thumbnails and store their scales on the registrar.

    Args:
        self (WSIRegistrar):
            Registrar this function is a method of.
        thumb_max (int):
            Longest reference edge in pixels (see `_read_thumbnail_pair`).

    Returns:
        tuple[numpy.ndarray, numpy.ndarray]:
            Reference and moving RGB uint8 thumbnails of identical shape.

    """
    ref_rgb, tgt_rgb, ref_scale, tgt_scale = _read_thumbnail_pair(self, thumb_max)
    self.ref_thumb_scale_x, self.ref_thumb_scale_y = map(float, ref_scale)
    self.tgt_thumb_scale_x, self.tgt_thumb_scale_y = map(float, tgt_scale)
    logger.info(
        "[TIA] Thumbnail %dx%d | ref scale=(%.3f,%.3f) target scale=(%.3f,%.3f)",
        *ref_rgb.shape[1::-1],
        *ref_scale,
        *tgt_scale,
    )
    return ref_rgb, tgt_rgb


def _ncc_score(
    img_a: np.ndarray,
    img_b: np.ndarray,
    mask: np.ndarray | None = None,
) -> float:
    """Return the normalized cross-correlation (NCC) of two gray images.

    1 means identical up to brightness and contrast, 0 means unrelated.
    Differently stained sections stay well below 1 even when well aligned.

    Args:
        img_a (numpy.ndarray):
            ``(H, W)`` image.
        img_b (numpy.ndarray):
            Image of the same shape.
        mask (numpy.ndarray, optional):
            Only pixels where it is above 0 count. The backend passes the
            moving slide's tissue mask, so glass does not raise the score.

    Returns:
        float:
            Score between -1 and 1; 0 when either image is flat or the mask is
            empty.

    """
    if mask is not None:
        img_a, img_b = img_a[mask > 0], img_b[mask > 0]
    a = img_a.astype(np.float32).ravel()
    b = img_b.astype(np.float32).ravel()
    if a.size == 0:
        return 0.0
    a -= a.mean()
    b -= b.mean()
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-8))


def _write_qc_overlay(
    warped_ref_gray: np.ndarray,
    tgt_gray: np.ndarray,
    output_dir: str,
    ncc_score: float,
) -> None:
    """Save ``tia_registration_overlay.png``, a false-color view of the fit.

    The aligned reference is green and the moving slide red: well-aligned
    tissue looks yellow to black, misaligned edges show a green or red fringe.
    The NCC score is printed in the top-left corner.

    Args:
        warped_ref_gray (numpy.ndarray):
            Reference thumbnail warped onto the moving thumbnail.
        tgt_gray (numpy.ndarray):
            Moving thumbnail, same shape.
        output_dir (str):
            Destination folder.
        ncc_score (float):
            Score to print.

    """
    h_t, w_t = tgt_gray.shape[:2]
    overlay = np.zeros((h_t, w_t, 3), dtype=np.uint8)
    overlay[..., 1] = warped_ref_gray  # green (OpenCV is BGR)
    overlay[..., 2] = tgt_gray  # red

    label = f"NCC={ncc_score:.4f}"
    cv2.putText(
        overlay,
        label,
        (12, 28),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.8,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )

    out_path = os.path.join(output_dir, "tia_registration_overlay.png")
    cv2.imwrite(out_path, overlay)
    logger.info(f"[TIA] QC overlay saved → {out_path}")


def _register_tia(self) -> None:
    """Register the pair with TIAToolbox and store the result.

    Sets ``thumb_matrix`` (reference to moving thumbnail pixels), the four
    thumbnail scales, ``quality`` and ``registration_ok``. Reads the ``tia_*``
    settings documented on `rocqipath.tools.registration.config.TiaOptions`.

    Raises:
        DependencyError:
            If TIAToolbox is not installed.
        RuntimeError:
            If either thumbnail holds no tissue or TIAToolbox cannot register
            the pair.

    """
    tia = _load_tia()
    cfg = self.config
    logger.info(f"[TIA] Running TIAToolbox registration (transforms={self.transforms!r})")

    ref_rgb, tgt_rgb = _paired_thumbnails(self, cfg["tia_thumb_size"])
    fixed_gray, moving_gray = tia.match_histograms(
        _preprocess_image(ref_rgb), _preprocess_image(tgt_rgb)
    )

    device = _resolve_device(cfg["tia_device"])
    logger.info(f"[TIA] Tissue masks ({TISSUE_MODEL}) on {device}")
    fixed_mask, moving_mask = _tissue_masks(tia, fixed_gray, moving_gray, device, self.temp_dir)
    for role, name, mask in (
        ("reference", self.ref_name, fixed_mask),
        ("moving", self.tgt_name, moving_mask),
    ):
        if not mask.any():
            raise RuntimeError(f"[TIA] no tissue found in the {role} thumbnail ({name}); cannot register.")
    if cfg["keep_valis_diagnostics"]:
        masks_path = os.path.join(self.temp_dir, "tia_tissue_masks.png")
        cv2.imwrite(masks_path, np.hstack([fixed_mask, moving_mask]) * 255)

    try:
        transform, *_ = tia.prealignment(
            fixed_gray,
            moving_gray,
            fixed_mask,
            moving_mask,
            dice_overlap=cfg["tia_dice_overlap"],
            rotation_step=cfg["tia_rotation_step"],
        )
        logger.info("[TIA] Prealignment (rigid) done")
        if self.transforms == "all":
            transform = tia.DFBRegister().register(
                _rgb3(fixed_gray),
                _rgb3(moving_gray),
                fixed_mask,
                moving_mask,
                transform_initializer=transform,
            )
            logger.info("[TIA] DFBR (affine) done")
    except ValueError as exc:
        raise RuntimeError(f"[TIA] registration failed: {exc}") from exc

    # TIAToolbox maps moving → fixed pixels; thumb_matrix maps reference → moving.
    self.thumb_matrix = np.linalg.inv(np.asarray(transform, dtype=np.float64))

    h_t, w_t = moving_gray.shape[:2]
    warped = cv2.warpAffine(fixed_gray, self.thumb_matrix[:2], (w_t, h_t), borderValue=WHITE)
    ncc = _ncc_score(warped, moving_gray, moving_mask)
    record_quality(
        self, ncc, "ncc", cfg["tia_min_ncc_threshold"], ncc >= cfg["tia_min_ncc_threshold"]
    )
    _write_qc_overlay(warped, moving_gray, self.output_dir, ncc)
