"""Figures that show H&E, ground-truth IHC and predicted IHC side by side.

`visualize_side_by_side` draws, in this order:

1. ``<name>.png``: the three complete images.
2. ``<name>_<zoom>_<region>.png``: for every zoom and named region, the same
   crop of all three. Near its anchor (center or a corner) the crop is moved to
   the first place where at least half of the H&E is tissue.
3. With random crops: ``<name>_random_<zoom>_roi_NN.png``,
   ``<name>_random_roi_annotated.png`` (the complete images with all boxes) and
   ``<name>_random_roi_coords.json`` (seed, image size and boxes).

All boxes are in pixels of the input images, which must share one pixel
grid unless only the full view is drawn.
Zoom names are only labels for a crop size; nothing is magnified. PNG figures
that are already current are kept (see `rocqipath.visualization.figure_helpers`).

Images are opened with Pillow, which reads PNG, JPEG and TIFF (of a pyramid, the
full-resolution page) into memory: about 3 bytes per pixel for each image.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List, Optional, Sequence, Union

from PIL import Image

from rocqipath._internal.geometry import add_scale_bar, region_bbox
from rocqipath._internal.logging import logger
from rocqipath.io.images import large_images
from rocqipath.utils.exceptions import SlideNotFoundError
from rocqipath.visualization.config import CompareConfig
from rocqipath.visualization.figure_helpers import figure_key, is_current, save_panels
from rocqipath.visualization.roi import sample_rois

#: Preferred scale-bar length in micrometres for each named zoom.
_BAR_MICRONS = {"40x": 10, "20x": 20, "10x": 100, "5x": 500}


def _open_images(paths: Sequence[Union[str, Path]], crops: bool) -> List[Image.Image]:
    """Open the images as RGB and check that they cover the same pixel grid.

    Args:
        paths (sequence of path):
            H&E, ground truth and prediction.
        crops (bool):
            Whether crops will be cut, which needs a common pixel grid.

    Returns:
        List[PIL.Image.Image]:
            RGB images; pixels are read on first use where possible.

    Raises:
        SlideNotFoundError:
            If a file is missing.
        ValueError:
            If crops are wanted and the sizes differ by more than 5%.

    """
    for label, path in zip(("H&E", "Ground-truth IHC", "Predicted IHC"), paths):
        if not Path(path).is_file():
            raise SlideNotFoundError(f"{label} image not found: {path}")
    images = [Image.open(path) for path in paths]
    sizes = [image.size for image in images]
    if crops and len(set(sizes)) > 1:
        message = f"compare needs three images of the same size (one pixel grid); got {sizes}"
        if any(max(edges) > 1.05 * min(edges) for edges in zip(*sizes)):
            raise ValueError(message)
        logger.warning(f"{message}. Crops use the H&E coordinates.")
    return [image if image.mode == "RGB" else image.convert("RGB") for image in images]


def _scale_crops(
    crops: List[Image.Image], zoom: str, add_scale_bars: bool, mpp: Optional[float]
) -> List[Image.Image]:
    """Draw a scale bar on each crop.

    Args:
        crops (list of PIL.Image.Image):
            Crops of one size; they are never resized.
        zoom (str):
            Zoom label; it sets the preferred bar length.
        add_scale_bars (bool):
            ``False`` returns the crops unchanged.
        mpp (float, optional):
            Micrometres per pixel of the crops; without it no bar is drawn.

    Returns:
        List[PIL.Image.Image]:
            The crops, each with a bar. `rocqipath._internal.geometry.add_scale_bar`
            picks another round length, and labels it so, when the preferred
            one does not fit.

    """
    if not add_scale_bars:
        return crops
    if mpp is None:
        logger.warning("Scale bars skipped: set mpp (µm/px of the input images)")
        return crops
    return [add_scale_bar(crop, _BAR_MICRONS.get(zoom, 50), mpp) for crop in crops]


@large_images()
def visualize_side_by_side(
    he_path: Union[str, Path],
    gt_ihc_path: Union[str, Path],
    pred_ihc_path: Union[str, Path],
    save_path: Union[str, Path],
    config: CompareConfig,
) -> List[Path]:
    """Draw the full view, the named crops and the random crops of one case.

    Args:
        he_path (path):
            H&E image. Crops are placed on its tissue.
        gt_ihc_path (path):
            Ground-truth IHC image on the same pixel grid.
        pred_ihc_path (path):
            Predicted IHC image on the same pixel grid.
        save_path (path):
            Full-view figure; the names of the others start with its stem. PNG
            is used when it has no suffix.
        config (CompareConfig):
            Titles, regions, zooms and drawing settings.

    Returns:
        List[Path]:
            Every file that belongs to this run, drawn now or still current.

    Raises:
        SlideNotFoundError:
            If an image is missing.
        ValueError:
            If crops are drawn and the image sizes differ by more than 5%.

    """
    paths = [he_path, gt_ihc_path, pred_ihc_path]
    crops_wanted = bool(config.zooms and (config.regions or config.random_rois))
    images = _open_images(paths, crops_wanted)
    save_path = Path(save_path)
    if not save_path.suffix:
        save_path = save_path.with_suffix(".png")
    titles = [config.title_reference, config.title_truth, config.title_prediction]
    zooms = config.zoom_sizes()
    written: List[Path] = []

    def draw(name: str, note: str, zoom: str = "", crop: Any = None, boxes: Any = None) -> None:
        """Draw one figure unless the existing file is current.

        Args:
            name (str):
                Text added to the stem of ``save_path``.
            note (str):
                Text added to every panel title.
            zoom (str):
                Zoom label of a crop figure.
            crop (tuple, optional):
                ``(size, region)`` of a named crop or the four numbers of a
                box; ``None`` shows the complete images.
            boxes (dict, optional):
                Boxes to draw on the panels, by zoom label.

        """
        path = save_path.with_name(f"{save_path.stem}{name}{save_path.suffix}")
        written.append(path)
        bars = (config.scale_bars, config.mpp) if crop else None
        key = figure_key(paths, titles, config.dpi, name, crop, boxes, bars)
        if is_current(path, key):
            logger.info(f"Kept current figure: {path}")
            return
        panels = images
        if crop:
            box = region_bbox(*images[0].size, *crop, images[0]) if len(crop) == 2 else crop
            panels = _scale_crops([image.crop(box) for image in images], zoom, *bars)
        save_panels(panels, path, config.dpi, [title + note for title in titles], key, boxes)

    draw("", "")
    for zoom, size in zooms:
        for region in config.regions:
            place = region.replace("_", "-").title()
            draw(f"_{zoom}_{region}", f" ({zoom} — {place})", zoom, (size, region))
    if config.random_rois:
        rois = sample_rois(images[0], zooms, config.random_rois, config.roi_seed)
        for zoom, _size in zooms:
            for number, bbox in enumerate(rois[zoom], start=1):
                draw(
                    f"_random_{zoom}_roi_{number:02d}", f" (Random {zoom} — ROI_{number:02d})", zoom, bbox
                )
        draw("_random_roi_annotated", "", boxes=rois)
        coords = save_path.with_name(f"{save_path.stem}_random_roi_coords.json")
        named = {
            zoom: [{"roi_id": f"roi_{i:02d}", "bbox": list(bbox)} for i, bbox in enumerate(found, start=1)]
            for zoom, found in rois.items()
        }
        coords.write_text(
            json.dumps(
                {"seed": config.roi_seed, "image_size": list(images[0].size), "rois": named}, indent=2
            ),
            encoding="utf-8",
        )
        written.append(coords)
    for image in images:
        image.close()
    return written


__all__ = ["visualize_side_by_side"]
