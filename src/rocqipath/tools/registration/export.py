"""Write the registered moving slide as an OME-TIFF on the reference slide's grid.

Pixel ``(x, y)`` of the exported file and pixel ``(x, y)`` of the reference
slide at the exported pyramid level show the same tissue, so the pair can be
overlaid, compared or cut into patches with one set of coordinates.

How the file is made:

1. VALIS returns a lazy libvips image of the warped slide. For
   TIAToolbox, `_save_affine_streamed` warps the moving slide tile by tile:
   each output tile is mapped back into the moving slide, only that part is
   read, and the finished tiles are kept on disk until they are joined.
   Memory use therefore does not grow with slide size.
2. Areas with no moving-slide pixels are white, like glass.
3. `_write_ome_tiff` stores the reference slide's pixel size for the exported
   level in both the OME-XML and the TIFF resolution tags, so OpenSlide,
   QuPath and the other workflows measure areas correctly.

Output: a tiled (512 px), pyramidal, deflate-compressed (lossless) BigTIFF.

"""

from __future__ import annotations

import gc
import os
import shutil
import traceback
from typing import Any, Optional, Tuple

import cv2
import numpy as np
from PIL import Image
from tqdm.auto import tqdm

from rocqipath._internal.logging import logger
from rocqipath.io.magnification import slide_mpp
from rocqipath.io.vips import rgb_ome_xml

#: What VALIS's ``slide_io.save_ome_tiff`` passes to ``tiffsave`` (valis-wsi 1.2.0).
VALIS_TIFFSAVE = dict(
    compression="deflate",
    tile=True,
    pyramid=True,
    subifd=True,
    bigtiff=True,
    lossless=True,
    Q=100,
)

#: Side of the output tiles warped one at a time; larger tiles need more memory.
WARP_TILE_PX = 1024

try:
    import pyvips

    HAS_PYVIPS = True
except (ImportError, OSError):
    pyvips = None
    HAS_PYVIPS = False


def rgb_on_white(image: Image.Image) -> Image.Image:
    """Return an OpenSlide region as RGB with unscanned pixels painted white.

    OpenSlide marks pixels outside the scanned area as transparent black. A
    plain RGB conversion turns them into black, which looks like dense tissue.

    Args:
        image (PIL.Image.Image):
            Region from ``read_region``, usually RGBA.

    Returns:
        PIL.Image.Image:
            RGB image of the same size.

    """
    if image.mode != "RGBA":
        return image.convert("RGB")
    white = Image.new("RGB", image.size, "white")
    white.paste(image, mask=image.getchannel("A"))
    return white


def reference_mpp(self) -> Tuple[float, float, str]:
    """Return the reference slide's level-0 pixel size.

    Returns:
        tuple:
            ``(mpp_x, mpp_y, source)`` in micrometres per pixel. ``source`` is
            ``"metadata"``, or ``"magnification"`` when the recorded size is
            missing, implausible or tied to an objective the user corrected; the
            size implied by the magnification is returned then (see
            `rocqipath.io.magnification.slide_mpp`).

    """
    return slide_mpp(self.slide_ref.properties, self.ref_magnification_plan.base_magnification)


def save_aligned_wsi(self, level: int = 0, output_path: Optional[str] = None) -> str:
    """Save the registered moving slide on the reference slide's pixel grid.

    VALIS output includes the non-rigid warp unless ``transforms="rigid"``.
    TIAToolbox output applies one affine transform to the whole slide.
    Interpolation is bicubic and areas without moving-slide pixels are white.
    With VALIS, any ``crop`` other than ``"reference"`` gives a file that does
    not match the reference slide's grid.

    Args:
        self (WSIRegistrar):
            Registrar this function is a method of.
        level (int):
            Reference pyramid level whose size and resolution the file gets.
            Default 0 (full resolution, largest file). Higher levels are
            smaller and faster but lose detail.
        output_path (str, optional):
            Destination file. Default
            ``<output_dir>/<moving name>_aligned_level-<level>.ome.tiff``.

    Returns:
        str:
            Absolute path of the saved file.

    Raises:
        RuntimeError:
            If `register_slides` has not run successfully.
        ValueError:
            If the reference slide has no such pyramid level.
        ImportError:
            If pyvips/libvips is not installed.

    Examples:
        >>> registrar.register_slides("tia")  # doctest: +SKIP
        >>> registrar.save_aligned_wsi(level=1)  # doctest: +SKIP

    """
    if self.valis_obj is None and self.thumb_matrix is None:
        raise RuntimeError("Nothing to save: run register_slides() first.")
    if not HAS_PYVIPS:
        raise ImportError(
            "Aligned-slide export requires pyvips/libvips. Install 'rocqipath[valis]' or 'rocqipath[tia]'."
        )
    if not 0 <= level < len(self.slide_ref.level_dimensions):
        raise ValueError(
            f"Invalid reference pyramid level {level}: the reference slide has "
            f"{len(self.slide_ref.level_dimensions)} level(s)."
        )
    if output_path is None:
        stem = os.path.splitext(os.path.basename(self.path_tgt))[0]
        output_path = os.path.join(self.output_dir, f"{stem}_aligned_level-{level}.ome.tiff")
    output_path = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    if self.method != "valis":
        return self._save_affine_streamed(level, output_path)
    logger.info(f"[SAVE] Warping {self.tgt_name} at level {level} -> {output_path}")
    warped = self._slide_tgt_valis.warp_slide(
        level=level, non_rigid=self.transforms == "all", crop=True
    )
    _write_ome_tiff(self, warped, level, output_path)
    logger.info(f"[SAVE] Saved aligned slide -> {output_path}")
    return output_path


def _write_ome_tiff(self, image: Any, level: int, output_path: str) -> None:
    """Write an RGB image as a pyramidal OME-TIFF tagged with its pixel size.

    Args:
        self (WSIRegistrar):
            Registrar this function is a method of.
        image (pyvips.Image):
            Aligned RGB image on the reference grid at ``level``.
        level (int):
            Reference pyramid level of ``image``; scales the pixel size.
        output_path (str):
            Destination file.

    """
    downsample = float(self.slide_ref.level_downsamples[level])
    mpp_x, mpp_y, source = reference_mpp(self)
    if source != "metadata":
        logger.warning(
            f"[SAVE] {os.path.basename(self.path_ref)} has no plausible pixel size; tagging the "
            f"aligned slide with {mpp_x:g} um/px (level 0), as its "
            f"{self.ref_magnification_plan.base_magnification:g}x objective implies."
        )
    mpp_x, mpp_y = mpp_x * downsample, mpp_y * downsample
    image = image.copy(xres=1000.0 / mpp_x, yres=1000.0 / mpp_y)
    ome_xml = rgb_ome_xml(
        image.width, image.height, os.path.basename(output_path), mpp_x, mpp_y
    )
    image.set_type(pyvips.GValue.gstr_type, "image-description", ome_xml)
    # 512 px: VALIS's tile size for slides it reads through libvips/OpenSlide.
    # Operation.call rather than image.tiffsave: pyvips's attribute closure would keep
    # the image (and its open tiles) alive in the traceback if the save fails.
    pyvips.Operation.call(
        "tiffsave", image, output_path, tile_width=512, tile_height=512, **VALIS_TIFFSAVE
    )


def _affine_for_level(self, output_level: int, source_level: int) -> np.ndarray:
    """Return the affine from moving-slide to reference-slide level pixels.

    ``thumb_matrix`` maps reference-thumbnail to moving-thumbnail pixels. Export
    needs the opposite direction between two pyramid levels, so the matrix is
    inverted and combined with the thumbnail scales and level downsamples.

    Args:
        self (WSIRegistrar):
            Registrar this function is a method of.
        output_level (int):
            Reference pyramid level being written.
        source_level (int):
            Moving pyramid level being read.

    Returns:
        numpy.ndarray:
            3x3 matrix taking ``(x, y, 1)`` at ``source_level`` to
            ``output_level``.

    """
    ref_ds = float(self.slide_ref.level_downsamples[output_level])
    tgt_ds = float(self.slide_tgt.level_downsamples[source_level])
    ref_thumb_to_level = np.diag(
        [self.ref_thumb_scale_x / ref_ds, self.ref_thumb_scale_y / ref_ds, 1.0]
    )
    tgt_level_to_thumb = np.diag(
        [tgt_ds / self.tgt_thumb_scale_x, tgt_ds / self.tgt_thumb_scale_y, 1.0]
    )
    return ref_thumb_to_level @ np.linalg.inv(self.thumb_matrix) @ tgt_level_to_thumb


def _save_affine_streamed(self, level: int, output_path: str) -> str:
    """Warp the moving slide tile by tile with ``thumb_matrix`` and save it.

    The moving pyramid level read is the coarsest one that is still at least
    as sharp as the output, judged by the fitted transform, so slides scanned
    at different magnifications neither lose detail nor get resampled twice.

    Args:
        self (WSIRegistrar):
            Registrar this function is a method of.
        level (int):
            Reference pyramid level to write.
        output_path (str):
            Destination file.

    Returns:
        str:
            ``output_path``.

    """
    out_w, out_h = self.slide_ref.level_dimensions[level]
    to_reference = self._affine_for_level(level, 0)
    source_px_per_output_px = 1.0 / np.sqrt(abs(np.linalg.det(to_reference[:2, :2])))
    # 5 % slack: level downsamples and fitted scales are rarely exactly 2 or 4.
    source_level = int(self.slide_tgt.get_best_level_for_downsample(source_px_per_output_px * 1.05))
    source_w, source_h = self.slide_tgt.level_dimensions[source_level]
    source_ds = float(self.slide_tgt.level_downsamples[source_level])
    affine = self._affine_for_level(level, source_level)
    inverse = np.linalg.inv(affine)

    tile_size = WARP_TILE_PX
    tiles_x = (out_w + tile_size - 1) // tile_size
    tiles_y = (out_h + tile_size - 1) // tile_size
    logger.info(
        "[SAVE] Streaming %dx%d output in %d tiles (ref L%d, target L%d)",
        out_w,
        out_h,
        tiles_x * tiles_y,
        level,
        source_level,
    )

    # Tiles live in the backend work folder (<case>/<backend>/tiles), never in system temp.
    tile_dir = os.path.join(self.temp_dir, "tiles")
    shutil.rmtree(tile_dir, ignore_errors=True)
    os.makedirs(tile_dir, exist_ok=True)
    tile_images = mosaic = None
    previous_cache = pyvips.cache_get_max()
    try:
        tile_paths = []
        with tqdm(
            total=tiles_x * tiles_y,
            desc="[SAVE] Warping tiles",
            unit="tile",
            leave=True,
            dynamic_ncols=True,
        ) as progress:
            for row in range(tiles_y):
                for col in range(tiles_x):
                    ox, oy = col * tile_size, row * tile_size
                    width = min(tile_size, out_w - ox)
                    height = min(tile_size, out_h - oy)
                    corners = np.array(
                        [
                            [ox, oy, 1],
                            [ox + width, oy, 1],
                            [ox, oy + height, 1],
                            [ox + width, oy + height, 1],
                        ],
                        dtype=np.float64,
                    ).T
                    source_corners = inverse @ corners
                    margin = 2
                    sx1 = max(0, int(np.floor(source_corners[0].min())) - margin)
                    sy1 = max(0, int(np.floor(source_corners[1].min())) - margin)
                    sx2 = min(source_w, int(np.ceil(source_corners[0].max())) + margin)
                    sy2 = min(source_h, int(np.ceil(source_corners[1].max())) + margin)

                    tile = np.full((tile_size, tile_size, 3), 255, dtype=np.uint8)
                    if sx2 > sx1 and sy2 > sy1:
                        patch = rgb_on_white(
                            self.slide_tgt.read_region(
                                (int(round(sx1 * source_ds)), int(round(sy1 * source_ds))),
                                source_level,
                                (sx2 - sx1, sy2 - sy1),
                            )
                        )
                        local = affine[:2].copy()
                        local[:, 2] += affine[:2, :2] @ np.array(
                            [sx1, sy1], dtype=np.float64
                        ) - np.array([ox, oy], dtype=np.float64)
                        tile[:height, :width] = cv2.warpAffine(
                            np.asarray(patch),
                            local,
                            (width, height),
                            flags=cv2.INTER_CUBIC,  # VALIS warps with bicubic
                            borderMode=cv2.BORDER_CONSTANT,
                            borderValue=(255, 255, 255),
                        )
                        patch.close()

                    tile_path = os.path.join(tile_dir, f"tile_{row:06d}_{col:06d}.v")
                    pyvips.Image.new_from_memory(
                        tile.tobytes(), tile_size, tile_size, 3, "uchar"
                    ).write_to_file(tile_path)
                    tile_paths.append(tile_path)
                    progress.update(1)

        tile_images = [pyvips.Image.new_from_file(path, access="sequential") for path in tile_paths]
        mosaic = pyvips.Image.arrayjoin(tile_images, across=tiles_x).crop(0, 0, out_w, out_h)

        _write_ome_tiff(self, mosaic, level, output_path)
    except Exception as exc:
        # The traceback's frames still hold pyvips images (and so open tile files).
        traceback.clear_frames(exc.__traceback__)
        raise
    finally:
        # libvips keeps the tile files open while any image or cached operation uses them;
        # Windows cannot delete open files, so drop every reference before removing the tiles.
        del tile_images, mosaic
        gc.collect()
        pyvips.cache_set_max(0)
        pyvips.cache_set_max(previous_cache)
        shutil.rmtree(tile_dir, ignore_errors=True)
        if os.path.exists(tile_dir):
            logger.warning(f"[SAVE] Could not remove export tiles in {tile_dir}; delete it manually.")

    logger.info("[SAVE] Saved streamed aligned WSI → %s", output_path)
    return output_path
