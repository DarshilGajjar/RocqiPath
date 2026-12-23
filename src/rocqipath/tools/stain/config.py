"""Settings for the ``train_stain_normalizer`` and ``normalize_stain`` workflows.

Both workflows share `StainConfig`: training uses all of it except ``resume``,
normalizing uses ``method``, ``stains`` and ``resume``.

"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Literal

from rocqipath.utils.exceptions import ConfigurationError
from rocqipath._internal.validation import require, validate_fraction

from rocqipath._internal.base_config import ADVANCED, BaseConfig

NORMALIZER_TYPES = frozenset({"reinhard", "macenko", "vahadane"})


@dataclass
class StainConfig(BaseConfig):
    """Settings for `rocqipath.train_stain_normalizer` and `rocqipath.normalize_stain`.

    Training fits one normalizer to reference patches and saves its weights;
    normalizing applies saved weights to other images so their stain colors
    match the reference.

    Args:
        method ({"reinhard", "macenko", "vahadane"}):
            Normalization algorithm. Reinhard matches color statistics and is
            fastest; Macenko and Vahadane estimate the stain vectors and keep
            the glass white. All three need the ``stain`` extra (TIAToolbox).
            Default ``macenko``.
        stains (list of str):
            Only use images whose path contains one of these folder names
            (exact, case-sensitive), e.g. ``["he"]``, the default. ``["all"]``
            uses every image. Files listed one by one are always used.
        fit_min_tissue (float):
            Training only. Smallest tissue fraction of a reference patch, 0 to
            1, default 0.1. Raise it to fit on dense tissue only; 0 lets bare
            glass into the target color.
        max_train_patches (int):
            Training only, Macenko and Vahadane. Number of patches fitted
            together, picked at random with a fixed seed; default 1000. Memory
            grows by about 6 MB per patch, so lower it on a small machine.
        resume (bool):
            Normalizing only. Keep outputs that were already made from the same
            source file with the same weights. Default ``False`` redoes all.

    Raises:
        ConfigurationError:
            If ``method`` is unknown, ``fit_min_tissue`` is outside 0 to 1, or
            ``max_train_patches`` is below 1.

    Examples:
        >>> StainConfig(method="Reinhard").method
        'reinhard'

    """

    method: Literal["reinhard", "macenko", "vahadane"] = "macenko"
    stains: List[str] = field(default_factory=lambda: ["he"])
    fit_min_tissue: float = 0.1
    max_train_patches: int = field(default=1000, metadata=ADVANCED)
    resume: bool = False

    def __post_init__(self) -> None:
        """Lower-case the method, split a comma-separated ``stains`` and validate."""
        require(
            self.method.lower() in NORMALIZER_TYPES,
            f"method must be one of {sorted(NORMALIZER_TYPES)}; got '{self.method}'",
            exception_type=ConfigurationError,
        )
        self.method = self.method.lower()
        validate_fraction(
            self.fit_min_tissue,
            name="fit_min_tissue",
            message=f"fit_min_tissue must be in [0, 1]; got {self.fit_min_tissue}",
            exception_type=ConfigurationError,
        )
        require(
            self.max_train_patches >= 1,
            f"max_train_patches must be >= 1; got {self.max_train_patches}",
            exception_type=ConfigurationError,
        )
        if isinstance(self.stains, str):
            self.stains = [stain.strip() for stain in self.stains.split(",") if stain.strip()]


__all__ = ["NORMALIZER_TYPES", "StainConfig"]
