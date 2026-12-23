"""Stain normalization: make slides from different batches share one color.

Scanners, reagents and section thickness shift the colors of the same stain.
Normalizing recolors patches to match reference patches, so that a model or a
threshold sees comparable input. Reinhard, Macenko and Vahadane are available.

1. `rocqipath.train_stain_normalizer` fits a normalizer to reference patches
   and saves its weights.
2. `rocqipath.normalize_stain` applies the weights to other patches.

The classes exported here do the same for single images in memory. All methods
assume hematoxylin and eosin. They need the ``stain`` extra (TIAToolbox).

Examples:
    >>> import rocqipath as rp
    >>> weights = rp.train_stain_normalizer("reference/", "results/")  # doctest: +SKIP
    >>> rp.normalize_stain("patches/", "results/", normalizer=weights)  # doctest: +SKIP

"""

from rocqipath._internal.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(
    __name__,
    {
        "MacenkoNormalizer": ".normalizers",
        "ReinhardNormalizer": ".normalizers",
        "StainConfig": ".config",
        "VahadaneNormalizer": ".normalizers",
        "get_normalizer": ".normalizers",
    },
)
