"""Settings of the ``quantify_ihc`` workflow.

`rocqipath.quantify_ihc` accepts these fields as keywords or as one
``QuantifyIHCConfig`` object. The method they control is described step by step in
``rocqipath.analysis.ihc.quantifier``.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from rocqipath._internal.base_config import ADVANCED, BaseConfig
from rocqipath._internal.validation import require, validate_fraction, validate_positive
from rocqipath.io.magnification import DEFAULT_TARGET_MAGNIFICATION


@dataclass
class QuantifyIHCConfig(BaseConfig):
    """Settings for `rocqipath.quantify_ihc`.

    Tile sizes are pixels at ``target_magnification``, where one pixel is about
    0.5 um at 20x and 0.25 um at 40x. Cell sizes are in micrometres, so they
    hold at every magnification.

    Args:
        label (str):
            Marker name copied into the results, e.g. ``"CD8"``. It does not
            change the numbers. Default ``"Cell"``.
        detector ({"cellpose", "threshold"}):
            How cells are found. ``"cellpose"`` (default) outlines every cell with
            the Cellpose model and calls each one positive or negative; it needs
            the ``cellpose`` extra and is slow without a GPU. ``"threshold"``
            groups dark brown pixels with a separate Otsu threshold in every tile;
            it needs no model but finds positive cells only, so there are no
            negative cells and no percentage, and touching cells count as one.
        dab_threshold (float):
            Mean DAB optical density (base 10) from which a cell is positive,
            default 0.15, a starting value. The same value is used for every cell of every slide.
            Raising it gives fewer positive cells. Try 0.2 to 0.3 for nuclear
            markers such as Ki-67, where the whole nucleus is brown. Check it on
            tiles you have labelled yourself: it depends on the staining and
            the scanner. Used by the Cellpose detector only.
        cell_expansion_um (float):
            Width in micrometres of the rim around each outline that is measured
            together with it, default 1, a starting value. It catches membrane stain (CD3, CD8)
            outside the nucleus; 0 measures the outline alone, and a wide rim
            picks up stain of the neighbours. Used by the Cellpose detector
            only.
        patch_size (int):
            Tile edge in pixels, default 512. With Cellpose it changes memory use
            and hardly the counts. With ``"threshold"`` it changes counts, because
            each tile gets its own threshold: smaller tiles follow local staining
            but more of them hold no real positive cell, where background brown
            is counted; larger tiles let dark cells hide pale ones.
        tissue_threshold (float):
            Smallest fraction of tissue pixels (0 to 1) a tile needs to be
            analysed, default 0.10. Raising it skips tiles at the tissue edge,
            which lowers both the cell count and the tissue area.
        target_magnification (float):
            Objective magnification at which cells are found, default 20. It may
            not exceed the slide's own. 40 shows Cellpose more detail and takes
            about four times as long.
        source_magnification (float, optional):
            Objective of the slide's full-resolution image. Overrides the slide
            metadata; needed for plain TIFFs that do not record it. If it
            contradicts the objective in the file, the recorded pixel size is
            ignored too and areas use the usual one for this objective. ``None``
            (default) reads it from the slide or an earlier result.
        paired_source_magnification (float, optional):
            The same for the ``compare_to`` slide. ``None`` (default) reads it from
            that slide.
        min_cell_area_um2 (float):
            Smallest cell area in square micrometres, default 12.5 (a disc 4 um
            across). Raising it drops debris and small cells; lowering it counts
            more specks. The outline is measured, without its rim.
        max_cell_area_um2 (float, optional):
            Largest cell area in square micrometres. ``None`` or 0 (default) sets
            no limit. Larger cells are left out entirely, not split.
        save_plots (bool):
            Save figures of the first analysed tiles, with positive cells
            outlined in red and negative cells in blue. Default ``True``.
        max_plots (int):
            Largest number of figures per slide or comparison, default 10; the
            first analysed tiles are used, from the top left.
        dpi (int):
            Resolution of the figures, default 150.
        cellpose_weights_path (str, optional):
            Local Cellpose 4 weights file, for machines without internet or for
            your own trained model. ``None`` (default) uses the published model;
            Cellpose downloads it (about 1.2 GB) on first use.
        cellpose_device ({"auto", "cpu", "cuda"}):
            Where the model runs. ``"auto"`` (default) uses the GPU when there is
            one.
        cellpose_batch_size (int):
            Number of 256 px windows the model handles at once, default 8. Lower
            it when the GPU runs out of memory; it does not change the results.

    Raises:
        ValueError:
            If a size or ``dab_threshold`` is not positive,
            ``cell_expansion_um`` is negative, ``tissue_threshold`` is outside 0
            to 1, ``max_cell_area_um2`` is below ``min_cell_area_um2``, or
            ``detector`` or ``cellpose_device`` is not one of its choices.

    """

    label: str = "Cell"
    detector: Literal["cellpose", "threshold"] = "cellpose"
    dab_threshold: float = 0.15
    cell_expansion_um: float = 1.0

    patch_size: int = 512
    tissue_threshold: float = 0.10
    target_magnification: float = DEFAULT_TARGET_MAGNIFICATION
    source_magnification: float | None = None
    paired_source_magnification: float | None = None
    min_cell_area_um2: float = 12.5
    max_cell_area_um2: float | None = None
    save_plots: bool = True
    max_plots: int = 10
    dpi: int = 150

    cellpose_weights_path: str | None = field(default=None, metadata=ADVANCED)
    cellpose_device: Literal["auto", "cpu", "cuda"] = field(default="auto", metadata=ADVANCED)
    cellpose_batch_size: int = field(default=8, metadata=ADVANCED)

    def __post_init__(self) -> None:
        """Convert numbers given as text and check their ranges."""
        self.patch_size = int(self.patch_size)
        self.cellpose_batch_size = int(self.cellpose_batch_size)
        self.tissue_threshold = float(self.tissue_threshold)
        self.target_magnification = float(self.target_magnification)
        self.dab_threshold = float(self.dab_threshold)
        self.cell_expansion_um = float(self.cell_expansion_um)
        self.min_cell_area_um2 = float(self.min_cell_area_um2)
        self.max_cell_area_um2 = (
            float(self.max_cell_area_um2) if self.max_cell_area_um2 not in (None, "", 0) else None
        )
        self.cellpose_weights_path = self.cellpose_weights_path or None
        for name, choices in (
            ("detector", ("cellpose", "threshold")),
            ("cellpose_device", ("auto", "cpu", "cuda")),
        ):
            value = getattr(self, name)
            require(value in choices, f"{name} must be one of {choices}; got {value!r}")
        for name in (
            "patch_size",
            "target_magnification",
            "dab_threshold",
            "min_cell_area_um2",
            "cellpose_batch_size",
        ):
            validate_positive(getattr(self, name), name=name)
        validate_fraction(self.tissue_threshold, name="tissue_threshold")
        require(self.cell_expansion_um >= 0, "cell_expansion_um must be >= 0")
        require(
            self.max_cell_area_um2 is None or self.max_cell_area_um2 >= self.min_cell_area_um2,
            "max_cell_area_um2 must be >= min_cell_area_um2",
        )


__all__ = ["QuantifyIHCConfig"]
