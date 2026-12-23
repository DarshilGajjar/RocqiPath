"""Registration quality: scores, thresholds and pictures for visual checks.

Every backend reports how well a pair was registered in the same four values,
which travel with the aligned slide (item ``meta``, ``summary["cases"]`` and
the slide's ``_manifest.json``):

- ``quality_score``: the measurement, or ``None`` when the backend had none.
- ``quality_metric``: ``"ncc"`` (TIAToolbox: normalized
  cross-correlation inside the moving slide's tissue, higher is better) or
  ``"error_um"`` (VALIS: median distance between matched features after
  registration, in micrometres, lower is better).
- ``quality_threshold``: the limit from the settings, or ``None``.
- ``quality_ok``: ``True`` or ``False`` against that limit, ``None`` when
  there is no score or no limit to judge it by.

A score below the NCC limit is logged as a warning and the slide is still
exported, so it can be inspected. A VALIS error above
``valis__max_acceptable_error_um`` raises instead.

"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional, Tuple

import cv2
import numpy as np

from rocqipath._internal.geometry import resize_twostep as _resize_twostep
from rocqipath._internal.logging import logger
from rocqipath.tools.registration.export import reference_mpp, rgb_on_white

#: Longest side, in pixels, of the slide images drawn in the VALIS QC pictures.
OVERLAY_MAX_PX = 4000


def record_quality(
    self,
    score: Optional[float],
    metric: str,
    threshold: Optional[float],
    ok: Optional[bool],
) -> None:
    """Store a registration score on the registrar and warn when it is too low.

    Args:
        self (WSIRegistrar):
            Registrar this function is a method of.
        score (float or None):
            Measured quality; ``None`` when it could not be measured.
        metric (str):
            ``"ncc"`` or ``"error_um"``.
        threshold (float or None):
            Limit from the settings; ``None`` when none is set.
        ok (bool or None):
            Whether the score meets the limit; ``None`` when unknown.

    """
    # Plain Python types: VALIS yields numpy ones, which JSON manifests cannot hold.
    score = None if score is None else float(score)
    ok = None if ok is None else bool(ok)
    self.quality = {
        "quality_score": score,
        "quality_metric": metric,
        "quality_threshold": threshold,
        "quality_ok": ok,
    }
    self.registration_ok = ok is not False
    pair = f"{self.tgt_name} onto {self.ref_name}"
    shown = "not measured" if score is None else f"{score:.4f}"
    if ok is False:
        logger.warning(
            f"[LOW QUALITY] {self.method} registration of {pair}: {metric} {shown} misses the "
            f"threshold {threshold:g}. The slide is probably misaligned; check the "
            f"registration overlay in {self.output_dir} before using it."
        )
    else:
        logger.info(f"[QC] {self.method} registration of {pair}: {metric} {shown}")


def _check_registration_quality(self, error_df: Any) -> None:
    """Record the VALIS registration error and enforce its limit.

    VALIS reports, for each moving slide, the median distance between matched
    features on the full-resolution reference grid, multiplied by the moving
    slide's recorded pixel size. That is undone here and the reference slide's
    pixel size applied, because the distance is counted in reference pixels.
    The error comes from the features VALIS matched itself, so it can look good
    when those matches are wrong: check the overlay too.

    The full table is saved as ``valis_registration_summary.csv`` first, so it
    is there to inspect when the limit is exceeded. Its ``*_D`` columns are
    VALIS's own values.

    Args:
        self (WSIRegistrar):
            Registrar this function is a method of.
        error_df (pandas.DataFrame or None):
            Table returned by ``Valis.register`` or ``register_micro``.

    Raises:
        RuntimeError:
            If the error exceeds ``max_acceptable_error_um``.

    """
    threshold = self.valis_cfg.max_acceptable_error_um
    column = "rigid_D" if self.transforms == "rigid" else "non_rigid_D"
    distances = None
    if error_df is not None and not error_df.empty:
        csv_path = os.path.join(self.output_dir, "valis_registration_summary.csv")
        error_df.to_csv(csv_path, index=False)
        logger.info(f"[QC] Registration summary saved -> {csv_path}")
        if column in error_df.columns:
            distances = error_df[column].dropna()  # the reference slide's own row is empty
    if distances is None or distances.empty:
        logger.warning(f"[QC] VALIS returned no {column} for {self.tgt_name}; error not measured.")
        record_quality(self, None, "error_um", threshold, None)
        return

    pixels = float(distances.mean() / self._slide_tgt_valis.resolution)
    error_um = pixels * float(np.mean(reference_mpp(self)[:2]))
    ok = None if threshold is None else error_um <= threshold
    if ok is False:
        raise RuntimeError(
            f"[QC] Registration error {error_um:.2f} µm of {self.tgt_name} exceeds "
            f"max_acceptable_error_um={threshold:g}."
        )
    record_quality(self, error_um, "error_um", threshold, ok)


def _save_valis_overlay(self) -> None:
    """Save three pictures of the registered pair for a visual check.

    Both slides are drawn at the first pyramid level no longer than
    `OVERLAY_MAX_PX`. Glass shared by both slides is white. A failure is only
    logged: a missing picture must not discard a finished registration.

    Files written to the case folder:

    - ``valis_registration_overlay.png``: both slides blended 50/50.
    - ``valis_registration_sidebyside.png``: reference left, moving right.
    - ``valis_registration_diffmap.png``: absolute difference, black through
      red and yellow to white. Edges of the same shape drawn twice mean
      misalignment; filled areas are usually stain differences.

    """
    non_rigid = self.transforms == "all"

    def warp(slide) -> np.ndarray:
        """Warp one VALIS slide at a bounded size."""
        for level, (width, height) in enumerate(slide.slide_dimensions_wh):
            if max(width, height) <= OVERLAY_MAX_PX:
                return np.asarray(slide.warp_slide(level, non_rigid=non_rigid))[..., :3]
        return slide.warp_img(non_rigid=non_rigid)  # no small level: use VALIS's thumbnail

    def glass(rgb: np.ndarray) -> np.ndarray:
        """Return 255 where a pixel is bright background (Otsu on LAB lightness)."""
        lightness = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)[..., 0]
        return cv2.threshold(lightness, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]

    def save(kind: str, bgr: np.ndarray) -> None:
        """Write one picture into the case folder."""
        path = os.path.join(self.output_dir, f"valis_registration_{kind}.png")
        cv2.imwrite(path, bgr)
        logger.info(f"[VALIS] QC image saved -> {path}")

    try:
        reference, moving = warp(self._slide_ref_valis), warp(self._slide_tgt_valis)
        h, w = reference.shape[:2]
        moving = cv2.resize(moving, (w, h), interpolation=cv2.INTER_LINEAR)
        background = (glass(reference) == 255) & (glass(moving) == 255)

        blend = cv2.addWeighted(reference, 0.5, moving, 0.5, 0)
        blend[background] = 255
        save("overlay", cv2.cvtColor(blend, cv2.COLOR_RGB2BGR))

        separator = np.full((h, 6, 3), 255, dtype=np.uint8)
        pair = np.concatenate([reference, separator, moving], axis=1)
        save("sidebyside", cv2.cvtColor(pair, cv2.COLOR_RGB2BGR))

        difference = cv2.cvtColor(cv2.absdiff(reference, moving), cv2.COLOR_RGB2GRAY)
        heat = cv2.applyColorMap(difference, cv2.COLORMAP_HOT)  # already BGR
        heat[background] = 255
        save("diffmap", heat)
    except Exception as exc:
        logger.warning(f"[VALIS] Could not save QC images: {exc}")


def _read_hq_center_crop(
    slide: Any,
    window: Tuple[int, int],
    read_level: int,
    out_px: int,
) -> Tuple[Any, int, float]:
    """Read a crop around the slide center and resize it to a square.

    Args:
        slide (openslide.OpenSlide):
            Slide to read.
        window (tuple[int, int]):
            ``(width, height)`` of the crop in level-0 pixels.
        read_level (int):
            Wanted pyramid level; clamped to the levels the slide has.
        out_px (int):
            Side of the returned image in pixels.

    Returns:
        tuple:
            ``(PIL.Image, level used, downsample of that level)``.

    """
    read_level = max(0, min(int(read_level), slide.level_count - 1))
    ds = float(slide.level_downsamples[read_level])
    location = tuple((full - size) // 2 for full, size in zip(slide.dimensions, window))
    size = tuple(max(1, int(round(value / ds))) for value in window)
    image = rgb_on_white(slide.read_region(location, read_level, size))
    return _resize_twostep(image, out_px), read_level, ds


def qc_center_patch_side_by_side(
    reference_path: str,
    moving_path: str,
    out_png: str,
    *,
    reference_level: int = 3,
    patch_size: int = 512,
    reference_read_level: int = 0,
    moving_read_level: int = 0,
    title: str = "",
    dpi: int = 300,
    show: bool = False,
) -> str:
    """Save the centers of the reference and aligned slides side by side.

    Both panels show the same field of view. Its size is ``patch_size`` pixels
    at ``reference_level`` of the reference slide. The aligned slide covers the
    same area as the reference whatever level it was exported at, so its window
    is scaled by the ratio of the two slides' sizes.

    Args:
        reference_path (str):
            Reference slide.
        moving_path (str):
            Aligned moving slide.
        out_png (str):
            PNG to write; parent folders are created.
        reference_level (int):
            Reference pyramid level that sets the field of view. Higher shows
            more tissue in less detail. Default 3, clamped to the last level.
        patch_size (int):
            Side of each panel in pixels. Default 512.
        reference_read_level (int):
            Pyramid level the reference panel is read from. Default 0
            (sharpest, most memory).
        moving_read_level (int):
            Same for the aligned slide.
        title (str):
            Figure title; empty for none.
        dpi (int):
            Resolution of the saved figure. Default 300.
        show (bool):
            Also show the figure interactively.

    Returns:
        str:
            Absolute path of the PNG.

    Raises:
        RuntimeError:
            If OpenSlide or matplotlib is not installed.
        FileNotFoundError:
            If either slide does not exist.

    Examples:
        >>> qc_center_patch_side_by_side("he.svs", "aligned.ome.tiff", "qc.png")  # doctest: +SKIP

    """
    try:
        import openslide
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise RuntimeError(f"Missing QC dependency: {exc}") from exc

    for label, p in (("Reference", reference_path), ("Moving", moving_path)):
        if not Path(p).is_file():
            raise FileNotFoundError(f"{label} file not found: {p}")

    reference_slide = openslide.OpenSlide(str(reference_path))
    moving_slide = openslide.OpenSlide(str(moving_path))
    try:
        resolved_reference_level = min(reference_level, reference_slide.level_count - 1)
        ds_ref = float(reference_slide.level_downsamples[resolved_reference_level])
        window_px = int(round(patch_size * ds_ref))
        moving_window = tuple(
            max(1, round(window_px * moving / reference))
            for moving, reference in zip(moving_slide.dimensions, reference_slide.dimensions)
        )

        reference_img, reference_read_level_used, reference_ds = _read_hq_center_crop(
            reference_slide, (window_px, window_px), reference_read_level, patch_size
        )
        moving_img, moving_read_level_used, moving_ds = _read_hq_center_crop(
            moving_slide, moving_window, moving_read_level, patch_size
        )

        fig, axes = plt.subplots(1, 2, figsize=(12, 6))
        axes[0].imshow(reference_img, interpolation="none")
        axes[0].set_title(
            f"Reference L{resolved_reference_level} (ds={ds_ref:.2f}) | "
            f"read-L{reference_read_level_used} (ds={reference_ds:.2f})\n"
            f"{patch_size} px output from {window_px} L0 px window"
        )
        axes[0].axis("off")

        axes[1].imshow(moving_img, interpolation="none")
        axes[1].set_title(
            f"Moving read-L{moving_read_level_used} (ds={moving_ds:.2f})\n"
            f"same physical window — {patch_size} px output"
        )
        axes[1].axis("off")

        if title:
            fig.suptitle(title, fontsize=14, fontweight="bold")

        Path(out_png).parent.mkdir(parents=True, exist_ok=True)
        plt.tight_layout()
        plt.savefig(out_png, dpi=dpi, bbox_inches="tight")
        if show:
            plt.show()
        plt.close(fig)

        logger.info(f"[QC] Saved: {out_png}")
        return str(Path(out_png).resolve())
    finally:
        reference_slide.close()
        moving_slide.close()
