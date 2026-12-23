"""Tissue-region, TMA-core and paired-patch extraction.

Most users call `rocqipath.extract_tissue`, `rocqipath.extract_tma`
and `rocqipath.extract_patches`. The engines behind them are in
`rocqipath.tools.extraction.regions`, `rocqipath.tools.extraction.tma` and
`rocqipath.tools.extraction.patches`; settings are in
`rocqipath.tools.extraction.config`.

Exported here are the config classes, `extract_tissue_regions` for one slide, and
`ReversiblePatchExtractor`, which also stitches patches back into a slide.

"""

from rocqipath._internal.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(
    __name__,
    {
        "ExtractPatchesConfig": ".config",
        "ExtractTMAConfig": ".config",
        "ExtractTissueConfig": ".config",
        "ReversiblePatchExtractor": ".reversible",
        "extract_tissue_regions": ".regions",
    },
)
