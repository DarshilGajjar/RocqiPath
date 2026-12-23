"""The RocqiPath exceptions.

Errors specific to this package inherit from `RocqiPathError`. Bad arguments
and missing files can also raise the built-in ``TypeError``, ``ValueError`` and
``FileNotFoundError``, so catch those too when a script must go on::

    import rocqipath as rp

    try:
        rp.align("pairs/", "results/")
    except (rp.RocqiPathError, ValueError, OSError) as exc:
        print(f"Alignment failed: {exc}")

Hierarchy:
    ::

        RocqiPathError
        ├── ConfigurationError          bad or missing config values
        ├── SlideNotFoundError          a WSI path does not exist
        ├── RegistrationError           alignment / VALIS failure
        ├── ExtractionError             core or patch extraction failure
        └── DependencyError             optional dependency not installed

"""

from __future__ import annotations

__all__ = [
    "RocqiPathError",
    "ConfigurationError",
    "SlideNotFoundError",
    "RegistrationError",
    "ExtractionError",
    "DependencyError",
]


class RocqiPathError(Exception):
    """Base class for all ``rocqipath`` exceptions."""


class ConfigurationError(RocqiPathError):
    """Raised when a configuration value is missing, invalid, or inconsistent.

    Examples:
        >>> raise ConfigurationError("patch_size must be a positive integer")  # doctest: +SKIP

    """


class SlideNotFoundError(RocqiPathError, FileNotFoundError):
    """Raised when a WSI file path does not exist on disk.

    Inherits from `FileNotFoundError` so existing code that catches
    the built-in also catches this.

    """


class RegistrationError(RocqiPathError):
    """Slide registration did not produce a valid transform."""


class ExtractionError(RocqiPathError):
    """Raised when patch or core extraction fails for a slide."""


class DependencyError(RocqiPathError, ImportError):
    """Report a missing optional dependency.

    Inherits from `ImportError` so existing ``except ImportError``
    clauses continue to work.

    Examples:
        >>> raise DependencyError("valis", "pip install rocqipath[valis]")  # doctest: +SKIP

    """

    def __init__(self, package: str, install_hint: str = "") -> None:
        """Build the exception and format a human-readable message.

        Args:
            package (str):
                Name of the missing optional dependency (e.g. ``"tiatoolbox"``,
                ``"valis"``, ``"pyvips"``). Used verbatim in the error message
                and stored on the instance for programmatic inspection.
            install_hint (str, optional):
                A copy-pasteable install command shown to the user, e.g.
                ``"pip install rocqipath[stain]"``. When omitted, the message
                simply states that the dependency is missing without
                suggesting how to fix it.

        Attributes:
            package (str):
                Stored verbatim from the parameter.

        """
        self.package = package
        hint = f"  Install with: {install_hint}" if install_hint else ""
        super().__init__(f"Optional dependency '{package}' is not installed.{hint}")
