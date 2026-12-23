"""Write the figures and the Excel workbook of an IHC quantification.

* ``patch_<number>_x<left>_y<top>.png`` shows one tile and the cells found in it:
  positive cells outlined in red, negative cells in blue. ``left`` and ``top`` are
  pixels at the target magnification. A comparison shows the real slide in the top
  row and the predicted one below it.
* ``<real>_vs_<predicted>_ihc_counts.xlsx``, for `rocqipath.quantify_ihc` with
  ``compare_to=``. Sheet "Cell Counts" has one row per analysed tile and a last row
  for the whole slide; sheet "Summary Statistics" describes the positive cells per
  tile. "GT" ("ground truth") is the real slide.

All cells of the workbook hold plain values, not formulas, so every reader
shows the same numbers.

"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from skimage.segmentation import find_boundaries

from rocqipath._internal.logging import logger

#: One slide's part of a figure: caption, RGB tile, cell labels, mask of the positive cells.
Panel = Tuple[str, np.ndarray, np.ndarray, np.ndarray]


def _percent(positive: Optional[int], cells: Optional[int]) -> Optional[float]:
    """Return positive cells per 100 cells, ``None`` without cells."""
    return round(100 * positive / cells, 2) if cells else None


def _write_excel(results: List[Dict[str, Any]], output_path: str, detector: str) -> None:
    """Write per-tile counts and their statistics to an Excel workbook.

    Sheet "Cell Counts" columns: tile name; real positive cells (empty when the
    real slide has too little tissue in the tile and is not analysed there);
    predicted positive cells; predicted minus real, an empty real count taken as
    0. Then, for the Cellpose detector, the negative cells and the percentage of
    positive cells of each slide; for the threshold detector, the Otsu threshold
    used on each slide (darkness, 0 to 255; empty when the tile has too little brown
    to hold a cell). Last the two slide paths. The bottom row holds the sums, the
    percentages of the whole slides and the average thresholds.

    Sheet "Summary Statistics" gives, for each slide, the number of tiles, total
    positive cells, and the mean, median, population standard deviation, minimum
    and maximum of positive cells per tile ("N/A" without tiles). Tiles where the
    real slide is not analysed are left out of its column.

    Args:
        results (List[Dict[str, Any]]):
            One dict per tile with ``patch_name``, ``gt_path``, ``pred_path``, and
            for ``gt_`` and ``pred_`` each ``count`` (positive cells), ``cells``
            (all cells) and ``threshold``. The ``gt_`` values and the thresholds
            may be ``None``.
        output_path (str):
            Workbook to write; an existing file is replaced.
        detector (str):
            ``"cellpose"`` or ``"threshold"``; decides the middle columns.

    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    header_fill = PatternFill("solid", start_color="2F5597")
    band_fill = PatternFill("solid", start_color="DCE6F1")
    total_fill = PatternFill("solid", start_color="FFC000")
    header_font = Font(name="Arial", bold=True, color="FFFFFF", size=10)
    body_font = Font(name="Arial", size=10)
    bold_font = Font(name="Arial", bold=True, size=10)
    thin = Side(border_style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    def write_row(ws: Any, row: int, values: Sequence[Any], font: Font, fill: Any, height: float) -> None:
        """Write one formatted row; text in the body is left-aligned."""
        for col, value in enumerate(values, 1):
            cell = ws.cell(row=row, column=col, value=value)
            cell.font, cell.border = font, border
            left = isinstance(value, str) and row > 1
            cell.alignment = Alignment(horizontal="left" if left else "center", vertical="center")
            if fill:
                cell.fill = fill
            if isinstance(value, float):
                cell.number_format = "0.0" if ws.title == "Cell Counts" else "0.00"
        ws.row_dimensions[row].height = height

    def write_header(ws: Any, columns: Dict[str, int]) -> None:
        """Write the header row and set the column widths."""
        write_row(ws, 1, list(columns), header_font, header_fill, 22)
        for col, width in enumerate(columns.values(), 1):
            ws.column_dimensions[get_column_letter(col)].width = width

    def average(key: str) -> Optional[float]:
        """Mean of the tiles that have a value, ``None`` when none has."""
        values = [r[key] for r in results if r[key] is not None]
        return float(np.mean(values)) if values else None

    gt_counts = [r["gt_count"] for r in results if r["gt_count"] is not None]
    pred_counts = [r["pred_count"] for r in results]

    wb = Workbook()
    ws = wb.active
    ws.title = "Cell Counts"
    ws.freeze_panes = "A2"
    if detector == "cellpose":
        extra = {"GT Negative": 16, "Pred Negative": 16, "GT % Positive": 16, "Pred % Positive": 16}
    else:
        extra = {"GT OTSU threshold": 20, "Pred OTSU threshold": 22}
    write_header(ws, {
        "Patch Name": 30, "GT Positive": 18, "Pred Positive": 18, "Difference (Pred−GT)": 22,
        **extra, "GT Image Path": 45, "Pred Image Path": 45,
    })

    def classified(gt: Sequence[Optional[int]], pred: Sequence[Optional[int]]) -> List[Any]:
        """Negative cells and percentages from ``(positive, all cells)`` of each slide."""
        negatives = [None if cells is None else cells - positive for positive, cells in (gt, pred)]
        return [*negatives, _percent(*gt), _percent(*pred)]

    for row, r in enumerate(results, 2):
        values = [r["patch_name"], r["gt_count"], r["pred_count"], r["pred_count"] - (r["gt_count"] or 0)]
        if detector == "cellpose":
            values += classified((r["gt_count"], r["gt_cells"]), (r["pred_count"], r["pred_cells"]))
        else:
            values += [r["gt_threshold"], r["pred_threshold"]]
        values += [r["gt_path"], r["pred_path"]]
        write_row(ws, row, values, body_font, band_fill if row % 2 == 0 else None, 18)
    totals = ["TOTAL / AVERAGE", sum(gt_counts), sum(pred_counts), sum(pred_counts) - sum(gt_counts)]
    if detector == "cellpose":
        gt_cells, pred_cells = (sum(r[key] or 0 for r in results) for key in ("gt_cells", "pred_cells"))
        totals += classified((sum(gt_counts), gt_cells), (sum(pred_counts), pred_cells))
    else:
        totals += [average("gt_threshold"), average("pred_threshold")]
    write_row(ws, len(results) + 2, totals, bold_font, total_fill, 22)

    ws = wb.create_sheet("Summary Statistics")
    write_header(ws, {"Metric": 32, "Ground Truth": 20, "Predicted": 20})
    statistics = {
        "Patches Processed": len, "Total Positive": sum, "Mean / Patch": np.mean, "Median / Patch": np.median,
        "Std Dev": np.std, "Min Count": min, "Max Count": max,
    }
    for row, (metric, function) in enumerate(statistics.items(), 2):
        values = [round(float(function(counts)), 2) if counts else "N/A" for counts in (gt_counts, pred_counts)]
        write_row(ws, row, [metric, *values], body_font, band_fill if row % 2 == 0 else None, 18)

    wb.save(output_path)
    logger.info(f"Excel saved: {output_path}")


def _outlined(rgb: np.ndarray, labels: np.ndarray, positive: np.ndarray) -> np.ndarray:
    """Draw cell outlines on a copy of a tile.

    Args:
        rgb (numpy.ndarray):
            ``(H, W, 3)`` ``uint8`` RGB tile.
        labels (numpy.ndarray):
            ``(H, W)`` cell labels, 0 for background.
        positive (numpy.ndarray):
            ``(H, W)`` mask of the positive cells.

    Returns:
        numpy.ndarray:
            The tile with positive cells outlined in red and the others in blue.

    """
    drawn = rgb.copy()
    edge = find_boundaries(labels, mode="inner")
    drawn[edge & positive] = (255, 0, 0)
    drawn[edge & ~positive] = (0, 0, 255)
    return drawn


def _save_tile_plot(panels: Sequence[Panel], title: str, save_path: Path, dpi: int) -> None:
    """Save a figure with one row per slide: the tile, and the cells found in it.

    An outlined cell on the tile edge may be counted by the neighbouring tile.

    Args:
        panels (sequence of tuple):
            ``(caption, rgb, labels, positive)`` for each row.
        title (str):
            Text above the figure.
        save_path (Path):
            PNG file to write.
        dpi (int):
            Figure resolution.

    """
    from matplotlib.figure import Figure  # not pyplot: that would touch the caller's backend

    fig = Figure(figsize=(12, 6.5 * len(panels)))
    fig.suptitle(f"{title}\nred = positive, blue = negative")
    axes = fig.subplots(len(panels), 2, squeeze=False)
    for row, (caption, rgb, labels, positive) in zip(axes, panels):
        for ax, image in zip(row, (rgb, _outlined(rgb, labels, positive))):
            ax.imshow(image)
            ax.set_axis_off()
        row[0].set_title(caption, loc="left")
    fig.tight_layout()
    fig.savefig(save_path, dpi=dpi)
