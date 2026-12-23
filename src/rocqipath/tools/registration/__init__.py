"""Whole-slide registration: align a moving slide (IHC) to a reference (H&E).

Most users call `rocqipath.align`, which pairs, registers and exports whole
folders. `WSIRegistrar` does one pair step by step, for finer control.

Two backends share one interface and one output format:

- ``"valis"`` (`ValisOptions`): rigid plus local (non-rigid) warping. Most
  accurate, largest installation.
- ``"tia"`` (`TiaOptions`): TIAToolbox deep-feature affine registration.

Modules: `config` (settings), `pipeline` (folders of pairs), `registrar` (one
pair), `valis` and `tia_backend` (backends),
`export` (aligned OME-TIFF), `quality` (scores and QC pictures),
`grid_patches` (tissue grid), `models` (results).

"""

from rocqipath._internal.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(
    __name__,
    {
        "AlignConfig": ".config",
        "AlignedCaseResult": ".models",
        "TiaOptions": ".config",
        "ValisOptions": ".config",
        "WSIRegistrar": ".registrar",
    },
)
