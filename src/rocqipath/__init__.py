"""RocqiPath: whole-slide image processing for computational pathology.

Everything most users need is available from the top level::

    import rocqipath as rp

    regions = rp.extract_tissue("slides/", "results/", target_magnification=10)
    aligned = rp.align("pairs/", "results/")
    counts = rp.quantify_ihc("cd8_slides/", "results/", label="CD8")

Every workflow is called the same way,
``rp.<workflow>(inputs, output_dir, *, config=None, **settings)``, and returns
a `Result` listing the files it produced. `list_workflows`
shows them all. Settings are fields of each workflow's config class
(``rp.AlignConfig``, ``rp.QuantifyIHCConfig``, ...).

Nothing heavy is imported until it is used, so ``import rocqipath`` works
with no optional dependencies installed. Each workflow needs one install extra;
``rocqipath list`` on the command line shows which are ready. ``help(rp.align)``
documents a workflow and ``help(rp.AlignConfig)`` its settings.

The same workflows are available as ``rocqipath <workflow> INPUT OUTPUT`` on the
command line.

Warnings are hidden; ``rp.set_log_level("INFO")`` shows them.

"""

from __future__ import annotations

from rocqipath._internal.lazy import lazy_exports as _lazy_exports

# The single place the version is written; pyproject.toml reads it from here.
__version__ = "2.4.0"

_WORKFLOWS = (
    "align",
    "compare",
    "extract_patches",
    "extract_tissue",
    "extract_tma",
    "normalize_stain",
    "overlay_markers",
    "quantify_ihc",
    "train_stain_normalizer",
)
_ERRORS = (
    "ConfigurationError",
    "DependencyError",
    "ExtractionError",
    "RegistrationError",
    "RocqiPathError",
    "SlideNotFoundError",
)

__getattr__, __dir__, _lazy_all = _lazy_exports(
    __name__,
    {
        **{name: "rocqipath.api" for name in _WORKFLOWS},
        **{name: "rocqipath.utils.exceptions" for name in _ERRORS},
        "Item": "rocqipath.registry",
        "Result": "rocqipath.registry",
        "list_workflows": "rocqipath.registry",
        "run": "rocqipath.registry",
        "open_slide": "rocqipath.io.slide",
        "set_log_level": "rocqipath._internal.logging",
        "AlignConfig": "rocqipath.tools.registration.config",
        "TiaOptions": "rocqipath.tools.registration.config",
        "ValisOptions": "rocqipath.tools.registration.config",
        "QuantifyIHCConfig": "rocqipath.analysis.ihc.config",
        "ExtractPatchesConfig": "rocqipath.tools.extraction.config",
        "ExtractTMAConfig": "rocqipath.tools.extraction.config",
        "ExtractTissueConfig": "rocqipath.tools.extraction.config",
        "StainConfig": "rocqipath.tools.stain.config",
        "CompareConfig": "rocqipath.visualization.config",
        "MarkerProfile": "rocqipath.visualization.config",
        "OverlayCombo": "rocqipath.visualization.config",
        "OverlayConfig": "rocqipath.visualization.config",
    },
)

__all__ = ["__version__", *_lazy_all]
