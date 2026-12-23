"""Slide reading, magnification, file discovery, naming and output layout.

The building blocks below every workflow:

* `rocqipath.io.slide`: open a slide, resolve its scale, read at an exact zoom;
* `rocqipath.io.magnification`: the arithmetic behind it;
* `rocqipath.io.discovery` and `rocqipath.io.naming`: find slides and read
  sample and stain names out of file names;
* `rocqipath.io.manifest` and `rocqipath.io.inputs`: record a run and use it as
  the input of the next one;
* `rocqipath.io.output`, `rocqipath.io.images` and `rocqipath.io.vips`: write
  results.

Nothing is imported until a name is first used, so importing this package
needs no optional dependencies.

"""

from rocqipath._internal.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(
    __name__,
    {
        "DEFAULT_TARGET_MAGNIFICATION": ".magnification",
        "MagnificationPlan": ".magnification",
        "OutputLayout": ".output",
        "SlideReader": ".slide",
        "WSI_EXTENSIONS": ".discovery",
        "build_magnification_plan": ".magnification",
        "detect_wsi_format": ".discovery",
        "discover_matching_files": ".discovery",
        "discover_patch_pairs": ".discovery",
        "find_aligned_wsi": ".discovery",
        "is_wsi_file": ".discovery",
        "list_slides": ".discovery",
        "natural_sort_key": ".naming",
        "objective_magnification_from_properties": ".magnification",
        "safe_name": ".output",
    },
)
