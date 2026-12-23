"""Quality-control and publication figures.

Workflows, also available from the command line:

* `rocqipath.compare` draws H&E, ground-truth IHC and predicted IHC side by
  side, complete and as crops of the same place (`CompareConfig`).
* `rocqipath.overlay_markers` paints the masks of several markers over each
  other (`OverlayConfig`, `MarkerProfile`, `OverlayCombo`).

Helpers for a script or notebook:

* `plot_selector_map` draws a numbered grid of tissue cells on an image.
* `view_pairs` shows extracted patch pairs on screen.

Needs the ``viz`` extra.

"""

from rocqipath._internal.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(
    __name__,
    {
        "CompareConfig": ".config",
        "MarkerProfile": ".config",
        "OverlayCombo": ".config",
        "OverlayConfig": ".config",
        "plot_selector_map": ".grids",
        "view_pairs": ".pairs",
    },
)
