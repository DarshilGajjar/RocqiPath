"""Count the positive and negative cells of DAB-stained slides.

The quantifier turns a slide into a number of positive cells, negative cells and
their percentage, a tissue area and a density. It works for any marker stained
with the brown DAB chromogen: in the nucleus (Ki-67) or on the membrane around it
(CD3, CD8).

How one slide is processed:

1.  The slide is read at ``target_magnification``, in tiles of ``patch_size``
    pixels. A tile is skipped when less than ``tissue_threshold`` of its pixels
    are tissue (mean of R, G and B below 235).
2.  A tile is read with a margin around it (32 um for Cellpose, 16 um for the
    threshold detector at 20x and above, 32 px below), so a cell cut by the edge
    is seen whole.
3.  Cells are found and called positive or negative by one of the two detectors
    below.
4.  Cells smaller than ``min_cell_area_um2`` or larger than
    ``max_cell_area_um2`` are dropped. The areas are converted to pixels with the
    slide's pixel size. The tile holding a cell's centroid counts it.
5.  Tissue area is the number of tissue pixels in the processed tiles times the
    area of one pixel. Density is the number of positive cells divided by it.

``detector="cellpose"`` (default) first outlines every cell, then looks at its
stain, an order also used by DeepLIIF:

*   The Cellpose model outlines all cells, brown or blue, also when they touch.
*   Colour deconvolution gives the optical density of the DAB dye. It is averaged
    over the outline and a rim of ``cell_expansion_um`` around it, where a
    membrane marker sits. Rims of neighbours do not overlap.
*   The cell is positive when that mean is at least ``dab_threshold``. This one
    value holds for the whole run, so a cell gets the same call whatever else is
    in its tile.

``detector="threshold"`` needs no model and finds positive cells only:

*   Brown pixels have, in OpenCV HSV units, hue 5 to 20, saturation at least 30
    and value at most 220.
*   Darkness is ``255 - value``. Brown pixels above an Otsu threshold, computed
    from the brown pixels of this tile and its margin, are kept.
*   Groups smaller than the smallest cell are dropped and holes smaller than half
    of it are filled. Each connected group is one cell.

Pixel size comes from the slide metadata when it is plausible for the slide's
objective, otherwise from the objective itself; ``mpp_source`` in the results
says which. Doubling the pixel size makes the density four times smaller, so
check it before comparing slides.

What the numbers do not say:

*   ``dab_threshold`` and ``cell_expansion_um`` are starting values. They come from four
    labelled images of one public dataset (the DeepLIIF samples, nuclear stain,
    344 cells) and from drawn cells with a brown membrane, not from slides
    stained for CD3 or CD8. With the outlines of the human labels, 12 of 290 negative cells were called positive and 1 of 54
    positive cells was missed. Your staining and scanner differ: compare with tiles
    you have labelled yourself. The ``_cells.csv`` table holds the density
    of every cell, so another threshold can be tried without running the model
    again.
*   Cellpose can miss cells or outline debris, and two tiles can outline a cell on
    their common edge a little differently. Look at the figures.
*   The threshold detector gives no percentage of positive cells. Otsu always
    splits the brown pixels of a tile in two groups, so its result depends on what
    else is in the tile: brown background can be counted when a tile has no real
    positive cell, and pale cells can be lost next to dark ones. Touching cells
    are counted as one, and a clump wider than twice the margin that lies across a
    tile edge can be counted by both tiles.
*   Black borders and pen marks count as tissue.

Files written below ``<output_dir>/ihc_quantification/``:

*   ``<slide>/<slide>_ihc_results.json``: the numbers of one slide.
*   ``<slide>/<slide>_cells.csv``, Cellpose detector only: one row per cell with
    its centre ``x``, ``y`` in pixels of the full-resolution slide (0, 0 is the
    top left corner), ``area_um2`` of the outline, ``dab_od`` (mean DAB optical
    density) and ``positive`` (1 or 0). A later run with the threshold detector
    leaves this file as it is.
*   ``<slide>/patch_<number>_x<left>_y<top>.png``: figures of the first tiles.
*   ``batch_ihc_results.json``: a list of the slides' numbers, written for a
    folder or for several slides.
*   ``<real>_vs_<predicted>/``: for a comparison, ``..._ihc_results.json`` with the
    totals, ``..._ihc_counts.xlsx`` with one row per tile, and figures.

References:
    Stringer C., Wang T., Michaelos M., Pachitariu M., "Cellpose: a generalist
    algorithm for cellular segmentation", Nature Methods 18, 2021.

    Pachitariu M., Rariden M., Stringer C., "Cellpose-SAM: superhuman
    generalization for cellular segmentation", bioRxiv, 2025.

    Ghahremani P. et al., "Deep learning-inferred multiplex immunofluorescence for
    immunohistochemical image quantification", Nature Machine Intelligence 4,
    2022 (DeepLIIF; the idea only, no code is used).

    Ruifrok A.C., Johnston D.A., "Quantification of histochemical staining by
    color deconvolution", Analytical and Quantitative Cytology and Histology
    23(4), 2001.

    Otsu N., "A Threshold Selection Method from Gray-Level Histograms",
    IEEE Transactions on Systems, Man, and Cybernetics 9(1), 1979.

"""

from __future__ import annotations

import csv
import json
import os
import warnings
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple, Union

import cv2
import numpy as np
from skimage import filters, measure, morphology
from tqdm.auto import tqdm

from rocqipath._internal.logging import logger
from rocqipath.analysis.ihc import segmentation
from rocqipath.analysis.ihc.config import QuantifyIHCConfig
from rocqipath.analysis.ihc.report import Panel, _save_tile_plot, _write_excel
from rocqipath.io.discovery import is_wsi_file
from rocqipath.io.magnification import slide_mpp
from rocqipath.io.output import OutputLayout, safe_name
from rocqipath.io.slide import SlideReader as _SlideReader
from rocqipath.tools.tissue.masks import is_tissue as _shared_is_tissue
from rocqipath.tools.tissue.masks import tissue_mask as _shared_tissue_mask
from rocqipath.utils.exceptions import ExtractionError

PathLike = Union[str, Path]
#: Row and column slices that cut a tile out of its padded read.
Box = Tuple[slice, slice]

# Context read around each tile at 20x, in pixels; it grows with zoom and is never below 32.
# shortcut: groups wider than twice the margin can be split at a tile edge, and an edge cell outlined differently
# by two tiles can count twice or not at all; merge labels across tiles if that matters
_MARGIN_20X = {"cellpose": 64, "threshold": 32}
_FOLDER = "ihc_quantification"


class TileCells(NamedTuple):
    """What a detector found in one padded tile."""

    #: Accepted cells as an integer label image, 0 for background.
    labels: np.ndarray
    #: Boolean mask of the pixels of positive cells.
    positive: np.ndarray
    #: ``(row, column, area in pixels, DAB density or None, positive)`` of each cell of the tile itself.
    cells: List[Tuple[float, float, float, Optional[float], bool]]
    #: Otsu threshold on ``255 - value``; ``None`` for Cellpose or with too little brown.
    threshold: Optional[float]

    @property
    def positives(self) -> int:
        """Number of positive cells of the tile."""
        return sum(cell[4] for cell in self.cells)


def _unique_names(paths: Sequence[Path]) -> List[str]:
    """Give every slide its own output name.

    A slide keeps its file stem unless another slide of the run would write to
    the same folder. Slides that clash take, in order, ``<folder>_<stem>``,
    ``<folder>_<file name>`` and finally a running number.

    Args:
        paths (Sequence[Path]):
            Different slide files.

    Returns:
        List[str]:
            One name per path, still different after :func:`safe_name` and on
            case-insensitive disks.

    """
    choices = [
        (p.stem, f"{p.parent.name}_{p.stem}", f"{p.parent.name}_{p.name}", f"{p.parent.name}_{p.name}_{i}")
        for i, p in enumerate(paths, 1)
    ]
    picked = [0] * len(paths)
    while True:
        names = [options[pick] for options, pick in zip(choices, picked)]
        # "x" keeps safe_name from raising on a name without any safe character
        keys = [safe_name(f"x{name}").casefold() for name in names]
        uses = Counter(keys)
        clashing = [i for i, key in enumerate(keys) if uses[key] > 1 and picked[i] < 3]
        if not clashing:
            return names
        for i in clashing:
            picked[i] += 1


def _cell_totals(positive: int, total: int, detector: str) -> Dict[str, Any]:
    """Return total, negative and percentage, or ``None`` where negatives are not looked for."""
    if detector == "threshold":
        return {"total_cells": None, "negative": None, "percent_positive": None}
    return {
        "total_cells": total,
        "negative": total - positive,
        "percent_positive": round(100 * positive / total, 2) if total else None,
    }


def _density(count: int, area_mm2: float) -> Optional[float]:
    """Return cells per square millimetre, or ``None`` when there is no tissue."""
    return round(count / area_mm2, 2) if area_mm2 > 0 else None


class IHCQuantifier:
    """Find and classify the cells of slides and write the results.

    `rocqipath.quantify_ihc` runs this class. Use it directly to work with one
    slide at a time or to change a step by subclassing. The module docstring
    describes the method step by step.

    Args:
        cfg (QuantifyIHCConfig):
            Settings; ``None`` uses the defaults.
        output_dir (str):
            Results go to ``<output_dir>/ihc_quantification/``, created when
            missing.

    Attributes:
        cfg (QuantifyIHCConfig):
            The settings in use.
        failed (List[str]):
            ``"<file>: <reason>"`` for each slide the last :meth:`quantify_batch`
            could not analyse.
        outputs (List[Path]):
            Every file this object has written, in order.

    Raises:
        ImportError:
            If ``detector="cellpose"`` and the ``cellpose`` extra is not
            installed. The model is loaded here, before any slide is opened.
        FileNotFoundError:
            If ``cellpose_weights_path`` does not exist.
        RuntimeError:
            If ``cellpose_device="cuda"`` and torch sees no GPU.

    Examples:
        >>> from rocqipath.analysis.ihc import IHCQuantifier, QuantifyIHCConfig
        >>> quantifier = IHCQuantifier(QuantifyIHCConfig(label="CD8"), output_dir="results")  # doctest: +SKIP
        >>> quantifier.quantify_slide("slide_01.svs")["percent_positive"]  # doctest: +SKIP
        12.4

    """

    def __init__(self, cfg: QuantifyIHCConfig | None = None, output_dir: str = "./ihc_output"):
        """Store the settings, load the model and create the output folder."""
        self.cfg = cfg if cfg is not None else QuantifyIHCConfig()
        self._model = (
            segmentation._model(self.cfg.cellpose_weights_path, self.cfg.cellpose_device)
            if self.cfg.detector == "cellpose"
            else None
        )
        self.output_dir = os.path.abspath(output_dir)
        self.layout = OutputLayout(self.output_dir)
        self.layout.module_dir(_FOLDER)
        self.failed: List[str] = []
        self.outputs: List[Path] = []
        logger.info(
            f"IHC quantification with the {self.cfg.detector} detector in {self.cfg.patch_size} px tiles "
            f"at {self.cfg.target_magnification:g}x"
        )

    @staticmethod
    def _tissue_mask(rgb: np.ndarray) -> np.ndarray:
        """Return which pixels are tissue: mean of R, G and B below 235.

        Args:
            rgb (numpy.ndarray):
                ``(H, W, 3)`` tile.

        Returns:
            numpy.ndarray:
                Boolean ``(H, W)`` mask, used for the tile gate and the area.

        """
        return _shared_tissue_mask(rgb, method="mean_intensity", intensity_threshold=235)

    def _is_tissue(self, rgb: np.ndarray) -> bool:
        """Return whether at least ``tissue_threshold`` of a tile is tissue.

        Args:
            rgb (numpy.ndarray):
                ``(H, W, 3)`` tile without its margin.

        Returns:
            bool:
                ``True`` when the tile should be analysed.

        """
        return _shared_is_tissue(
            rgb, threshold=self.cfg.tissue_threshold, method="mean_intensity", intensity_threshold=235
        )

    @staticmethod
    def _target_mpp(slide: Any, plan: Any) -> Tuple[float, float, str]:
        """Return micrometres per pixel at the target magnification.

        Args:
            slide (SlideReader):
                Open slide whose metadata may hold a pixel size.
            plan (MagnificationPlan):
                Read plan of that slide.

        Returns:
            tuple:
                ``(mpp_x, mpp_y, source)``; ``source`` is ``"metadata"``, or
                ``"magnification"`` when the recorded value is missing or more
                than a factor of two away from what the objective implies, or when
                the user's source magnification contradicts the objective in the
                file. That case is logged as a warning.

        """
        recorded = [slide.properties.get(f"openslide.mpp-{axis}") for axis in "xy"]
        x, y, source = slide_mpp(slide.properties, plan.base_magnification)
        if source != "metadata":
            reason = (
                "No pixel size recorded" if recorded == [None, None]
                else f"Recorded pixel size {recorded[0]} x {recorded[1]} um/px rejected"
            )
            logger.warning(
                f"{reason}; using {x:.4f} um/px, the usual value for a {plan.base_magnification:g}x slide"
            )
        return x * plan.level0_per_target_pixel, y * plan.level0_per_target_pixel, source

    @staticmethod
    def _brown_mask(img_rgb: np.ndarray) -> np.ndarray:
        """Return which pixels are DAB brown.

        Args:
            img_rgb (numpy.ndarray):
                ``(H, W, 3)`` ``uint8`` RGB image.

        Returns:
            numpy.ndarray:
                Boolean mask of hue 5 to 20 (of 180), saturation >= 30 and
                value <= 220.

        """
        hsv = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2HSV)
        hue, saturation, value = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        return (hue >= 5) & (hue <= 20) & (saturation >= 30) & (value <= 220)

    def _brown_cells(self, rgb: np.ndarray, min_area: int) -> Tuple[np.ndarray, Optional[float]]:
        """Label groups of dark brown pixels: the ``"threshold"`` detector.

        Args:
            rgb (numpy.ndarray):
                ``(H, W, 3)`` ``uint8`` RGB tile, with its margin.
            min_area (int):
                Smallest group in pixels.

        Returns:
            tuple:
                ``(labels, threshold)``: the groups, and the Otsu threshold on
                ``255 - value``. The threshold is ``None`` when the image has fewer
                brown pixels than ``min_area``, so no cell is possible.

        """
        brown = self._brown_mask(rgb)
        if np.count_nonzero(brown) < min_area:
            return np.zeros(brown.shape, int), None

        darkness = 255 - rgb.max(axis=2)  # 255 minus HSV value
        threshold = float(filters.threshold_otsu(darkness[brown]))
        cells = (darkness > threshold) & brown
        # shortcut: min_size/area_threshold are deprecated in skimage 0.26; switch to max_size when the floor reaches 0.26
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            cells = morphology.remove_small_objects(cells, min_size=min_area)
            cells = morphology.remove_small_holes(cells, area_threshold=max(1, min_area // 2))
        return measure.label(cells), threshold

    def _analyse_tile(
        self, rgb: np.ndarray, core: Box = (slice(None), slice(None)), pixel_um2: float = 0.25
    ) -> TileCells:
        """Find the cells of one tile and call each positive or negative.

        Args:
            rgb (numpy.ndarray):
                ``(H, W, 3)`` ``uint8`` RGB tile, with its margin.
            core (tuple of slice):
                Rows and columns of the tile itself. Only cells whose centroid is
                inside are listed.
            pixel_um2 (float):
                Area of one pixel in square micrometres.

        Returns:
            TileCells:
                The label images cover the margin too.

        """
        cfg = self.cfg
        smallest = max(1, round(cfg.min_cell_area_um2 / pixel_um2))
        largest = cfg.max_cell_area_um2 / pixel_um2 if cfg.max_cell_area_um2 else float("inf")
        threshold = density = None
        if cfg.detector == "cellpose":
            labels = segmentation.segment_cells(
                self._model, rgb, min_size=smallest, batch_size=cfg.cellpose_batch_size
            )
            density = segmentation.dab_per_cell(rgb, labels, cfg.cell_expansion_um / pixel_um2**0.5)
        else:
            labels, threshold = self._brown_cells(rgb, smallest)

        y0, y1, _ = core[0].indices(rgb.shape[0])
        x0, x1, _ = core[1].indices(rgb.shape[1])
        accepted, positive, cells = [], [], []
        for region in measure.regionprops(labels):
            if not smallest <= region.area <= largest:
                continue
            stain = None if density is None else float(density[region.label])
            is_positive = stain is None or stain >= cfg.dab_threshold
            accepted.append(region.label)
            if is_positive:
                positive.append(region.label)
            row, column = region.centroid
            if y0 <= row < y1 and x0 <= column < x1:
                cells.append((row, column, float(region.area), stain, is_positive))
        return TileCells(
            np.where(np.isin(labels, accepted), labels, 0), np.isin(labels, positive), cells, threshold
        )

    def _tiles(self, size: Tuple[int, int], description: str) -> Iterator[Tuple[int, int]]:
        """Yield the top-left ``(x, y)`` of every tile, row by row, with a progress bar.

        Args:
            size (Tuple[int, int]):
                Slide ``(width, height)`` at the target magnification.
            description (str):
                Text shown next to the progress bar.

        """
        corners = [
            (x, y) for y in range(0, size[1], self.cfg.patch_size) for x in range(0, size[0], self.cfg.patch_size)
        ]
        yield from tqdm(corners, desc=f"  {description}", unit="patch")

    def _read_padded(self, slide: Any, x: int, y: int) -> Tuple[np.ndarray, Box]:
        """Read the tile at ``(x, y)`` with its margin, both clipped to the slide.

        Args:
            slide (SlideReader):
                Open slide with a read plan.
            x (int):
                Left edge of the tile at the target magnification.
            y (int):
                Top edge of the tile at the target magnification.

        Returns:
            tuple:
                The padded ``(H, W, 3)`` RGB array and the slices that cut the
                tile itself out of it.

        """
        width, height = slide.target_dimensions
        margin = max(32, round(_MARGIN_20X[self.cfg.detector] * self.cfg.target_magnification / 20))
        left, top = max(0, x - margin), max(0, y - margin)
        right, bottom = min(x + self.cfg.patch_size, width), min(y + self.cfg.patch_size, height)
        size = (min(width, right + margin) - left, min(height, bottom + margin) - top)
        with slide.read_at_magnification((left, top), size) as image:
            rgb = np.array(image.convert("RGB"))
        return rgb, (slice(y - top, bottom - top), slice(x - left, right - left))

    def _write_json(self, path: Path, payload: Any) -> None:
        """Write ``payload`` as indented JSON and record the file in ``outputs``."""
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        self.outputs.append(path)

    def _panel(self, name: str, rgb: np.ndarray, core: Box, tile: Optional[TileCells]) -> Panel:
        """Cut one slide's part of a figure out of a padded tile; ``None`` was not analysed."""
        if tile is None:
            empty = np.zeros(rgb[core].shape[:2], int)
            return f"{name}: not counted", rgb[core], empty, empty > 0
        cellpose = self.cfg.detector == "cellpose"
        negatives = f", {len(tile.cells) - tile.positives} negative" if cellpose else ""
        otsu = "" if tile.threshold is None else f"  (Otsu {tile.threshold:.1f})"
        return (
            f"{name}: {tile.positives} positive{negatives}{otsu}", rgb[core], tile.labels[core], tile.positive[core]
        )

    def quantify_slide(
        self,
        wsi_path: str,
        *,
        name: Optional[str] = None,
        source_magnification: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Analyse one slide and write its results JSON, cell table and figures.

        Args:
            wsi_path (str):
                Slide or image file.
            name (str, optional):
                Output folder and file name; default the file stem. Two slides
                analysed under one name overwrite each other's results.
            source_magnification (float, optional):
                Objective of the full-resolution image, used when the settings do
                not give one. ``None`` reads it from the slide.

        Returns:
            dict:
                The content of the JSON file:

                * ``name``: output folder name.
                * ``slide``: file name of the slide.
                * ``path``: the slide's path as given.
                * ``label``: marker name.
                * ``detector``: ``"cellpose"`` or ``"threshold"``.
                * ``dab_threshold``: optical density from which a cell is
                  positive; ``None`` for the threshold detector.
                * ``total_positive``: number of positive cells.
                * ``total_negative``, ``total_cells``: number of negative and of
                  all cells; ``None`` for the threshold detector.
                * ``percent_positive``: positive cells per 100 cells; ``None``
                  for the threshold detector or without cells.
                * ``tissue_area_mm2``: tissue area in square millimetres.
                * ``density_per_mm2``: positive cells per square millimetre of
                  tissue; ``None`` when no tissue was found.
                * ``tissue_pixels``: tissue area in pixels at the target
                  magnification.
                * ``tissue_area_method``: always ``"pixel_mask"``.
                * ``mpp_x``, ``mpp_y``: micrometres per pixel at the target
                  magnification (not at full resolution).
                * ``mpp_source``: ``"metadata"`` or ``"magnification"``.

        Raises:
            ValueError:
                If the slide's objective is unknown or below
                ``target_magnification``.

        """
        cfg = self.cfg
        name = name or Path(wsi_path).stem
        logger.info(f"Slide {Path(wsi_path).name}")
        plots: List[Path] = []
        positive = total = tissue_pixels = tiles = 0
        with closing(_SlideReader(wsi_path)) as slide:
            plan = slide.configure_magnification(
                cfg.target_magnification, cfg.source_magnification or source_magnification
            )
            mpp_x, mpp_y, mpp_source = self._target_mpp(slide, plan)
            scale = plan.level0_per_target_pixel
            out_dir = self.layout.item_dir(_FOLDER, name)
            table = out_dir / f"{name}_cells.csv"
            unfinished = out_dir / f"{name}_cells.csv.part"  # an interrupted run must not look complete
            try:
                with open(unfinished, "w", newline="", encoding="utf-8") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(["x", "y", "area_um2", "dab_od", "positive"])
                    for x, y in self._tiles(slide.target_dimensions, name):
                        rgb, core = self._read_padded(slide, x, y)
                        if not self._is_tissue(rgb[core]):
                            continue
                        tiles += 1
                        tissue_pixels += int(np.count_nonzero(self._tissue_mask(rgb[core])))
                        tile = self._analyse_tile(rgb, core, mpp_x * mpp_y)
                        positive += tile.positives
                        total += len(tile.cells)
                        if cfg.detector == "cellpose":
                            for row, column, area, stain, is_positive in tile.cells:
                                writer.writerow([
                                    round((x + column - core[1].start + 0.5) * scale, 1),
                                    round((y + row - core[0].start + 0.5) * scale, 1),
                                    round(area * mpp_x * mpp_y, 2),
                                    round(stain, 4),
                                    int(is_positive),
                                ])
                        if cfg.save_plots and len(plots) < cfg.max_plots:
                            plots.append(out_dir / f"patch_{tiles:04d}_x{x}_y{y}.png")
                            _save_tile_plot(
                                [self._panel(cfg.label, rgb, core, tile)],
                                f"Patch {tiles:04d}  x={x}  y={y}",
                                plots[-1],
                                cfg.dpi,
                            )
                if cfg.detector == "cellpose":
                    os.replace(unfinished, table)
            finally:
                unfinished.unlink(missing_ok=True)

        area_mm2 = tissue_pixels * mpp_x * mpp_y / 1e6
        totals = _cell_totals(positive, total, cfg.detector)
        results = {
            "name": out_dir.name,
            "slide": Path(wsi_path).name,
            "path": str(wsi_path),
            "label": cfg.label,
            "detector": cfg.detector,
            "dab_threshold": cfg.dab_threshold if cfg.detector == "cellpose" else None,
            "total_positive": positive,
            "total_negative": totals["negative"],
            "total_cells": totals["total_cells"],
            "percent_positive": totals["percent_positive"],
            "tissue_area_mm2": round(area_mm2, 4),
            "density_per_mm2": _density(positive, area_mm2),
            "tissue_pixels": tissue_pixels,
            "tissue_area_method": "pixel_mask",
            "mpp_x": mpp_x,
            "mpp_y": mpp_y,
            "mpp_source": mpp_source,
        }
        logger.info(
            f"{positive:,} positive cells"
            + (f" of {total:,} ({totals['percent_positive']} %)" if cfg.detector == "cellpose" else "")
            + f" in {area_mm2:.3f} mm2 of tissue ({results['density_per_mm2']} per mm2)"
        )
        self._write_json(out_dir / f"{name}_ihc_results.json", results)
        self.outputs += [table] * (cfg.detector == "cellpose") + plots
        return results

    def quantify_slide_pair(
        self,
        gt_path: str,
        pred_path: str,
        *,
        source_magnification: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Analyse a real and a predicted slide on the same grid and compare them.

        The real slide is counted only in tiles where it has enough tissue itself,
        so its cells, tissue area and density equal :meth:`quantify_slide` and stay
        the same for every prediction. The predicted slide is counted in tiles
        where either slide has enough tissue, so cells predicted on empty glass
        are part of the comparison. A tile with tissue only on the prediction has
        an empty real count and threshold in the Excel file, stays out of the real
        slide's statistics per tile, and adds its predicted cells to the
        difference. For this reason predicted cells
        in a tile that the real slide barely touches have no real cells to compare
        with.

        With Cellpose both slides are held against the same ``dab_threshold``; with
        the threshold detector each slide gets its own Otsu threshold in each
        tile. Cells are compared as
        numbers per tile; they are not matched one to one. The real slide's pixel
        size sets the cell area limits of both. Output is named after
        both file stems, so predictions that share a file name need different
        output folders.

        Args:
            gt_path (str):
                Real ("ground truth") slide. Tissue area and pixel size come from
                this one.
            pred_path (str):
                Predicted slide. Must have the same size at the target
                magnification.
            source_magnification (float, optional):
                Objective of the real slide, used when the settings do not give
                one.

        Returns:
            dict:
                The content of the results JSON:

                * ``gt_slide``, ``pred_slide``: file names.
                * ``label``: marker name.
                * ``detector``, ``dab_threshold``: as in :meth:`quantify_slide`.
                * ``gt_positive``, ``pred_positive``: positive cells per slide.
                * ``gt_negative``, ``gt_total_cells``, ``gt_percent_positive`` and
                  the same with ``pred_``: as in :meth:`quantify_slide`; ``None``
                  for the threshold detector.
                * ``diff_absolute``: predicted minus real positive cells.
                * ``diff_pct``: that difference as a percentage of the real
                  positive cells; ``None`` when the real slide has none.
                * ``tissue_area_mm2``, ``tissue_pixels``: tissue of the real slide,
                  in the tiles where it has enough.
                * ``tissue_area_method``: always ``"ground_truth_pixel_mask"``.
                * ``gt_density_per_mm2``, ``pred_density_per_mm2``: positive cells per
                  square millimetre, both over the real slide's tissue area;
                  ``None`` when it has no tissue.
                * ``mpp_x``, ``mpp_y``, ``mpp_source``: as in :meth:`quantify_slide`,
                  for the real slide.
                * ``plots_saved``: number of figures written.
                * ``thresholding``: ``"fixed_dab_optical_density"`` for Cellpose,
                  ``"independent_otsu_per_image"`` for the threshold detector.

        Raises:
            ValueError:
                If the slides differ in size at the target magnification, or an
                objective is unknown or below ``target_magnification``.

        """
        name = f"{Path(gt_path).stem}_vs_{Path(pred_path).stem}"
        logger.info(f"Comparing {Path(gt_path).name} with {Path(pred_path).name}")
        rows: List[Dict[str, Any]] = []
        plots: List[Path] = []
        tissue_pixels = 0
        with closing(_SlideReader(gt_path)) as gt_slide, closing(_SlideReader(pred_path)) as pred_slide:
            plan = gt_slide.configure_magnification(
                self.cfg.target_magnification, self.cfg.source_magnification or source_magnification
            )
            pred_slide.configure_magnification(self.cfg.target_magnification, self.cfg.paired_source_magnification)
            size, pred_size = gt_slide.target_dimensions, pred_slide.target_dimensions
            if pred_size != size:
                raise ValueError(
                    f"Slides differ at {self.cfg.target_magnification:g}x: "
                    f"{size[0]}x{size[1]} vs {pred_size[0]}x{pred_size[1]}"
                )
            mpp_x, mpp_y, mpp_source = self._target_mpp(gt_slide, plan)
            out_dir = self.layout.item_dir(_FOLDER, name)

            for x, y in self._tiles(size, "real vs predicted"):
                gt_rgb, core = self._read_padded(gt_slide, x, y)
                pred_rgb, _ = self._read_padded(pred_slide, x, y)
                gt = None
                if self._is_tissue(gt_rgb[core]):
                    tissue_pixels += int(np.count_nonzero(self._tissue_mask(gt_rgb[core])))
                    gt = self._analyse_tile(gt_rgb, core, mpp_x * mpp_y)
                elif not self._is_tissue(pred_rgb[core]):
                    continue
                pred = self._analyse_tile(pred_rgb, core, mpp_x * mpp_y)
                row: Dict[str, Any] = {"patch_name": f"patch_{len(rows) + 1:04d}"}
                for who, tile in (("gt", gt), ("pred", pred)):
                    row[f"{who}_count"] = tile.positives if tile else None
                    row[f"{who}_cells"] = len(tile.cells) if tile else None
                    row[f"{who}_threshold"] = tile.threshold if tile else None
                rows.append({**row, "gt_path": str(gt_path), "pred_path": str(pred_path)})
                if self.cfg.save_plots and len(plots) < self.cfg.max_plots:
                    plots.append(out_dir / f"patch_{len(rows):04d}_x{x}_y{y}.png")
                    difference = row["pred_count"] - (row["gt_count"] or 0)
                    _save_tile_plot(
                        [self._panel("Real", gt_rgb, core, gt), self._panel("Predicted", pred_rgb, core, pred)],
                        f"Patch {len(rows):04d}  x={x}  y={y}  predicted - real: {difference:+d} positive",
                        plots[-1],
                        self.cfg.dpi,
                    )

        gt_total = sum(row["gt_count"] or 0 for row in rows)
        pred_total = sum(row["pred_count"] for row in rows)
        totals = {
            who: _cell_totals(positive, sum(row[f"{who}_cells"] or 0 for row in rows), self.cfg.detector)
            for who, positive in (("gt", gt_total), ("pred", pred_total))
        }
        difference = pred_total - gt_total
        area_mm2 = tissue_pixels * mpp_x * mpp_y / 1e6
        summary = {
            "gt_slide": Path(gt_path).name,
            "pred_slide": Path(pred_path).name,
            "label": self.cfg.label,
            "detector": self.cfg.detector,
            "dab_threshold": self.cfg.dab_threshold if self.cfg.detector == "cellpose" else None,
            "gt_positive": gt_total,
            "pred_positive": pred_total,
            **{f"{who}_{key}": value for who, values in totals.items() for key, value in values.items()},
            "diff_absolute": difference,
            "diff_pct": round(difference / gt_total * 100, 2) if gt_total else None,
            "tissue_area_mm2": round(area_mm2, 4),
            "tissue_pixels": tissue_pixels,
            "tissue_area_method": "ground_truth_pixel_mask",
            "gt_density_per_mm2": _density(gt_total, area_mm2),
            "pred_density_per_mm2": _density(pred_total, area_mm2),
            "mpp_x": mpp_x,
            "mpp_y": mpp_y,
            "mpp_source": mpp_source,
            "plots_saved": len(plots),
            "thresholding": (
                "fixed_dab_optical_density" if self.cfg.detector == "cellpose" else "independent_otsu_per_image"
            ),
        }
        logger.info(f"Real {gt_total:,}, predicted {pred_total:,} ({difference:+,}) in {area_mm2:.3f} mm2 of tissue")
        excel_path = out_dir / f"{name}_ihc_counts.xlsx"
        _write_excel(rows, str(excel_path), self.cfg.detector)
        self.outputs.append(excel_path)
        self._write_json(out_dir / f"{name}_ihc_results.json", summary)
        self.outputs.extend(plots)
        return summary

    def quantify_batch(
        self,
        slides: Union[PathLike, Sequence[PathLike]],
        *,
        magnifications: Mapping[Path, float] = {},
    ) -> List[Dict[str, Any]]:
        """Analyse several slides, going on when one of them fails.

        Every slide gets its own output folder: slides that share a file name take
        their parent folder's name in front (``slideA_region_001``). For a folder
        or more than one slide the list of results is also written to
        ``batch_ihc_results.json``. A slide that fails keeps the results file
        of an earlier run in the same folder; the list holds only this run.

        Args:
            slides (path or sequence of paths):
                Slide files and/or folders. The slides directly inside a folder
                are used, not those in its subfolders. A file given twice is
                analysed once.
            magnifications (Mapping[Path, float]):
                Known objective per slide path, used when the settings give no
                ``source_magnification``.

        Returns:
            list of dict:
                One :meth:`quantify_slide` result per analysed slide. Slides that failed
                are listed in :attr:`failed` instead.

        Raises:
            ExtractionError:
                If there is no slide, or none could be analysed.

        """
        given = [Path(slides)] if isinstance(slides, (str, Path)) else [Path(p) for p in slides]
        found: List[Path] = []
        for path in given:
            found += sorted(p for p in path.iterdir() if is_wsi_file(p.name)) if path.is_dir() else [path]
        paths = list(dict.fromkeys(found))
        self.failed = []
        if not paths:
            raise ExtractionError(f"No WSI files found in: {', '.join(map(str, given))}")

        results = []
        for path, name in zip(paths, _unique_names(paths)):
            try:
                results.append(
                    self.quantify_slide(str(path), name=name, source_magnification=magnifications.get(path))
                )
            except Exception as exc:
                failure = f"{path.name if name == path.stem else path}: {exc}"
                logger.error(failure)
                self.failed.append(failure)
        if not results:
            raise ExtractionError(f"IHC quantification failed for every slide ({'; '.join(self.failed)})")

        if len(paths) > 1 or given[0].is_dir():
            logger.info(f"{len(results)} slide(s), {sum(r['total_positive'] for r in results):,} positive cells")
            self._write_json(self.layout.module_dir(_FOLDER) / "batch_ihc_results.json", results)
        return results
