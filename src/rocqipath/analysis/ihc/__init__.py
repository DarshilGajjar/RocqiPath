"""IHC quantification: positive and negative cells on DAB-stained slides.

Most users call `rocqipath.quantify_ihc`. `QuantifyIHCConfig` holds its settings
and `IHCQuantifier` does the work, for one slide, several slides, or a real and
a predicted slide. The method is described in
``rocqipath.analysis.ihc.quantifier``.

"""

from rocqipath._internal.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(
    __name__,
    {
        "QuantifyIHCConfig": ".config",
        "IHCQuantifier": ".quantifier",
    },
)
