"""Stain normalizers: fit a target color, recolor images, save the weights.

The classes here wrap the normalizers of TIAToolbox (the ``stain`` extra).
The mathematics is TIAToolbox's; what this module adds is a brightness step,
a check that the image holds tissue, fitting on many patches, and small
``.npz`` weight files.

How an image is processed, for fitting and for transforming alike:

1. `standardize_brightness` scales the RGB values so that their 90th
   percentile becomes 255, which turns the glass white on scanners with a
   grey or tinted background.
2. Images that are gray or one flat color, or in which less than 10% of the
   pixels (`MIN_TISSUE_FRACTION`) are visibly stained, are refused with an
   `rocqipath.utils.exceptions.ExtractionError`. That is mostly glass, but also
   very pale tissue. There is too little stain to estimate, and the methods
   would paint such an image in full stain colors.
3. The TIAToolbox method runs. Its output is clipped to 0-255 and returned
   as ``uint8`` RGB of the same size.

The three methods:

* **Reinhard** matches the mean and standard deviation of each LAB channel.
  It is fast, but glass inside the image is tinted along with the tissue.
* **Macenko** finds the hematoxylin and eosin vectors from the angles of the
  optical-density pixels, and rescales each stain to the 99th percentile of
  the target.
* **Vahadane** is like Macenko, with the vectors found by sparse dictionary
  learning. TIAToolbox warns that its result depends on the scikit-learn
  version.

Every method is deterministic: the same image and weights give the same
pixels.

A weights file is a NumPy archive. It always holds ``method``; Reinhard adds
``means`` and ``stds`` (LAB, three values each); Macenko and Vahadane add
``sm`` (2 x 3 stain matrix) and ``maxC`` (99th percentile concentration of each
stain, in the same order). Macenko puts hematoxylin first. Vahadane orders its
rows before scaling them, so its first row is not always the bluer one and may
be a mix of both stains; the second row can hold negative values.

References:
    Reinhard *et al.*, "Color Transfer between Images", IEEE Computer
    Graphics and Applications 21(5), 2001.

    Macenko *et al.*, "A method for normalizing histology slides for
    quantitative analysis", ISBI 2009.

    Vahadane *et al.*, "Structure-Preserving Color Normalization and Sparse
    Stain Separation for Histological Images", IEEE TMI 35(8), 2016.

"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Union

import numpy as np

from rocqipath._internal.logging import logger
from rocqipath.tools.tissue.masks import tissue_fraction
from rocqipath.utils.exceptions import ConfigurationError, DependencyError, ExtractionError

#: Smallest tissue fraction from which a stain can be estimated. Below about
#: 0.1 the tissue mask inside Macenko and Vahadane starts to select glass.
MIN_TISSUE_FRACTION = 0.1


def standardize_brightness(image: np.ndarray) -> np.ndarray:
    """Scale image intensity so the 90th percentile maps to 255.

    The percentile is taken over all pixels and channels together, so the hue
    of the image is kept while its background becomes white.

    Args:
        image (np.ndarray):
            RGB ``uint8`` image.

    Returns:
        np.ndarray:
            New ``uint8`` image; unscaled when the 90th percentile is 0.

    """
    p = np.percentile(image, 90)
    if p <= 0:
        return image.astype(np.uint8)
    return np.clip(image * 255.0 / p, 0, 255).astype(np.uint8)


def od_tissue_fraction(rgb: np.ndarray, thresh: float = 0.15) -> float:
    """Return the fraction of tissue pixels, judged by optical density.

    Args:
        rgb (np.ndarray):
            RGB image. Pass it through `standardize_brightness` first, because
            plain glass with a value of 240 or less counts as tissue here.
        thresh (float):
            Optical density, summed over the three channels, above which a
            pixel counts as tissue. Raise it to ignore pale tissue.

    Returns:
        float:
            Fraction of tissue pixels, 0 to 1.

    """
    return tissue_fraction(rgb, method="optical_density_sum", optical_density_threshold=thresh)


def _prepare(image: np.ndarray) -> np.ndarray:
    """Standardize the brightness and refuse images without enough tissue.

    Args:
        image (np.ndarray):
            RGB ``uint8`` image.

    Returns:
        np.ndarray:
            Brightness-standardized copy.

    Raises:
        ExtractionError:
            If the image is gray or one flat color, or less than
            `MIN_TISSUE_FRACTION` of it is stained.

    """
    image = standardize_brightness(image)
    if (image == image[0, 0]).all():
        raise ExtractionError("no tissue to normalize: the image is one flat color")
    if (image == image[..., :1]).all():
        raise ExtractionError("no stain to normalize: the image is gray")
    fraction = od_tissue_fraction(image)
    if fraction < MIN_TISSUE_FRACTION:
        raise ExtractionError(
            f"too little or too pale tissue to estimate its stain: {fraction:.1%} of the "
            f"pixels are stained, {MIN_TISSUE_FRACTION:.0%} needed"
        )
    return image


class StainNormalizerBase:
    """Hold what the three normalizers share: the backend and the weights file.

    Attributes:
        method (str):
            Name of the method, also written into the weights file.

    """

    method = ""

    def __init__(self) -> None:
        """Create an unfitted normalizer.

        Raises:
            DependencyError:
                If TIAToolbox cannot be imported.

        """
        try:
            from tiatoolbox.tools.stainnorm import get_normalizer as tia_normalizer
        except ImportError as exc:
            raise DependencyError("tiatoolbox", "pip install rocqipath[stain]") from exc
        self._norm: Any = tia_normalizer(self.method)

    @staticmethod
    def _save_archive(path: Union[Path, str], **arrays: Any) -> Path:
        """Create the parent folder and write a NumPy archive to exactly ``path``.

        Args:
            path (Path or str):
                Destination file.
            **arrays:
                Arrays to store, by name.

        Returns:
            Path:
                The written file.

        """
        resolved = Path(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        with resolved.open("wb") as stream:
            np.savez(stream, **arrays)
        return resolved

    @classmethod
    def _load_archive(cls, path: Union[Path, str]) -> Dict[str, np.ndarray]:
        """Read a weights file and check that it belongs to this method.

        Args:
            path (Path or str):
                File written by ``save_weights``.

        Returns:
            Dict[str, np.ndarray]:
                The stored arrays by name.

        Raises:
            ExtractionError:
                If the file is missing or was fitted with another method.

        """
        resolved = Path(path)
        if not resolved.is_file():
            raise ExtractionError(f"Stain weights not found: {resolved}")
        with np.load(resolved) as archive:
            data = dict(archive)
        # Files without a method name are recognized by the arrays they hold.
        known = {"means": "reinhard", "tc": "macenko", "maxC": "vahadane"}
        stored = str(data["method"]) if "method" in data else next(
            (method for key, method in known.items() if key in data), None
        )
        if stored is None:
            raise ExtractionError(
                f"{resolved} does not hold complete stain weights. Retrain the normalizer."
            )
        if stored != cls.method:
            raise ExtractionError(
                f"{resolved} holds {stored} weights, not {cls.method}; use method={stored!r}"
            )
        return data


class ReinhardNormalizer(StainNormalizerBase):
    """Match the mean and spread of each LAB channel to a target.

    See the module description for the brightness and tissue checks applied to
    every image.

    Attributes:
        target_means (np.ndarray or None):
            Mean L, a and b of the target; ``None`` until fitted or loaded.
        target_stds (np.ndarray or None):
            Standard deviation of L, a and b of the target.

    References:
        Reinhard *et al.*, "Color Transfer between Images", IEEE Computer
        Graphics and Applications 21(5), 2001.

    Examples:
        >>> normalizer = ReinhardNormalizer().fit(target)  # doctest: +SKIP
        >>> recolored = normalizer.transform(image)  # doctest: +SKIP

    """

    method = "reinhard"

    def __init__(self) -> None:
        """Create an unfitted normalizer.

        Raises:
            DependencyError:
                If TIAToolbox cannot be imported.

        """
        super().__init__()
        self.target_means: Optional[np.ndarray] = None
        self.target_stds: Optional[np.ndarray] = None

    def _set_target(self, means: np.ndarray, stds: np.ndarray) -> "ReinhardNormalizer":
        """Store the target here and in the TIAToolbox normalizer.

        Args:
            means (np.ndarray):
                Mean L, a and b.
            stds (np.ndarray):
                Standard deviation of L, a and b.

        Returns:
            ReinhardNormalizer:
                This instance.

        """
        self.target_means = self._norm.target_means = means
        self.target_stds = self._norm.target_stds = stds
        return self

    def fit(self, target: np.ndarray) -> "ReinhardNormalizer":
        """Take the target colors from one image.

        Args:
            target (np.ndarray):
                ``(height, width, 3)`` RGB ``uint8`` image.

        Returns:
            ReinhardNormalizer:
                This fitted instance.

        Raises:
            ExtractionError:
                If ``target`` holds too little tissue.

        """
        return self.fit_from_patches([_prepare(target)])

    def fit_from_patches(self, patches: Iterable[np.ndarray]) -> "ReinhardNormalizer":
        """Take the target colors from all pixels of many patches together.

        Patches are read one at a time and only running sums are kept, so any
        number of them can be used.

        Args:
            patches (iterable of np.ndarray):
                RGB ``uint8`` patches. Every pixel counts equally; leave out
                patches of bare glass, because they pull the target to white.

        Returns:
            ReinhardNormalizer:
                This fitted instance.

        Raises:
            ExtractionError:
                If ``patches`` is empty.

        """
        pixels = 0
        total = np.zeros(3)
        total_squared = np.zeros(3)
        for patch in patches:
            lab = np.stack(self._norm.lab_split(standardize_brightness(patch)), axis=-1)
            lab = lab.reshape(-1, 3).astype(np.float64)
            total += lab.sum(axis=0)
            total_squared += (lab**2).sum(axis=0)
            pixels += len(lab)
        if not pixels:
            raise ExtractionError("No patches to fit the Reinhard normalizer on.")
        means = total / pixels
        return self._set_target(means, np.sqrt(np.maximum(total_squared / pixels - means**2, 0.0)))

    def transform(self, image: np.ndarray) -> np.ndarray:
        """Recolor an image to the fitted target.

        Args:
            image (np.ndarray):
                ``(height, width, 3)`` RGB ``uint8`` image.

        Returns:
            np.ndarray:
                RGB ``uint8`` image of the same size.

        Raises:
            ExtractionError:
                If the normalizer is not fitted, or the image holds too little
                tissue.

        """
        if self.target_means is None:
            raise ExtractionError("ReinhardNormalizer.transform called before fit().")
        return self._norm.transform(_prepare(image))

    def save_weights(self, path: Union[Path, str]) -> None:
        """Write the target colors to an ``.npz`` file.

        Args:
            path (Path or str):
                Destination; parent folders are created and an existing file is
                replaced.

        Raises:
            ExtractionError:
                If the normalizer is not fitted.

        """
        if self.target_means is None:
            raise ExtractionError("ReinhardNormalizer.save_weights called before fit().")
        path = self._save_archive(
            path, method=self.method, means=self.target_means, stds=self.target_stds
        )
        logger.debug(f"Reinhard weights saved: {path}")

    def load_weights(self, path: Union[Path, str]) -> "ReinhardNormalizer":
        """Read target colors written by `save_weights`.

        Args:
            path (Path or str):
                Weights file.

        Returns:
            ReinhardNormalizer:
                This instance, ready to transform.

        Raises:
            ExtractionError:
                If the file is missing or holds another method's weights.

        """
        data = self._load_archive(path)
        return self._set_target(data["means"], data["stds"])


class _StainMatrixNormalizer(StainNormalizerBase):
    """Share the code of the two methods that separate the stains.

    Attributes:
        stain_matrix_target (np.ndarray or None):
            2 x 3 optical-density vectors of the target; ``None`` until fitted
            or loaded.

    """

    def __init__(self) -> None:
        """Create an unfitted normalizer.

        Raises:
            DependencyError:
                If TIAToolbox cannot be imported.

        """
        super().__init__()
        self.stain_matrix_target: Optional[np.ndarray] = None

    def fit(self, target: np.ndarray) -> "_StainMatrixNormalizer":
        """Estimate the target stain vectors and strengths from one image.

        Args:
            target (np.ndarray):
                ``(height, width, 3)`` RGB ``uint8`` image. Stack several
                patches into one image to fit them together, without padding:
                black or colored filler counts as tissue.

        Returns:
            _StainMatrixNormalizer:
                This fitted instance.

        Raises:
            ExtractionError:
                If ``target`` holds too little tissue.

        """
        self._norm.fit(_prepare(target))
        self.stain_matrix_target = self._norm.stain_matrix_target
        return self

    def transform(self, image: np.ndarray) -> np.ndarray:
        """Recolor an image with the target stain vectors and strengths.

        Args:
            image (np.ndarray):
                ``(height, width, 3)`` RGB ``uint8`` image.

        Returns:
            np.ndarray:
                RGB ``uint8`` image of the same size.

        Raises:
            ExtractionError:
                If the normalizer is not fitted, or the image holds too little
                tissue.

        """
        if self.stain_matrix_target is None:
            raise ExtractionError(f"{type(self).__name__}.transform called before fit().")
        return self._norm.transform(_prepare(image))

    def hematoxylin(self, image: np.ndarray) -> np.ndarray:
        """Return the hematoxylin channel of an image.

        The stain vectors are estimated from ``image`` itself, so the
        normalizer need not be fitted. The channel belongs to the first vector
        found; with Vahadane it can include some eosin, so prefer Macenko for
        this.

        Args:
            image (np.ndarray):
                ``(height, width, 3)`` RGB ``uint8`` image.

        Returns:
            np.ndarray:
                ``(height, width)`` floats: transmitted light, about 1 where
                there is no hematoxylin (noise can exceed 1) and closer to 0
                where there is more.

        Raises:
            ExtractionError:
                If the image holds too little tissue.

        """
        image = _prepare(image)
        matrix = self._norm.extractor.get_stain_matrix(image)
        concentrations = self._norm.get_concentrations(image, matrix)
        return np.exp(-concentrations[:, 0].reshape(image.shape[:2]))

    def target_stains(self) -> np.ndarray:
        """Return the colors of the two target stains, for display.

        Returns:
            np.ndarray:
                ``(2, 3)`` RGB ``uint8`` values, in the order of
                `stain_matrix_target`.

        Raises:
            ExtractionError:
                If the normalizer is not fitted.

        """
        if self.stain_matrix_target is None:
            raise ExtractionError(f"{type(self).__name__}.target_stains called before fit().")
        return (255 * np.exp(-self.stain_matrix_target)).astype(np.uint8)

    def save_weights(self, path: Union[Path, str]) -> None:
        """Write the stain matrix and stain strengths to an ``.npz`` file.

        Args:
            path (Path or str):
                Destination; parent folders are created and an existing file is
                replaced.

        Raises:
            ExtractionError:
                If the normalizer is not fitted.

        """
        if self.stain_matrix_target is None:
            raise ExtractionError(f"{type(self).__name__}.save_weights called before fit().")
        path = self._save_archive(
            path, method=self.method, sm=self.stain_matrix_target, maxC=self._norm.maxC_target
        )
        logger.debug(f"{self.method} weights saved: {path}")

    def load_weights(self, path: Union[Path, str]) -> "_StainMatrixNormalizer":
        """Read weights written by `save_weights`.

        Macenko files that hold every target concentration (``tc``) instead of
        ``maxC`` are read too.

        Args:
            path (Path or str):
                Weights file.

        Returns:
            _StainMatrixNormalizer:
                This instance, ready to transform.

        Raises:
            ExtractionError:
                If the file is missing, incomplete, or holds another method's
                weights.

        """
        data = self._load_archive(path)
        self.stain_matrix_target = self._norm.stain_matrix_target = data["sm"]
        self._norm.maxC_target = (
            data["maxC"] if "maxC" in data else np.percentile(data["tc"], 99, axis=0).reshape(1, 2)
        )
        return self


class MacenkoNormalizer(_StainMatrixNormalizer):
    """Separate hematoxylin and eosin by angle, then recolor to the target.

    The pixels are projected on the plane of their two main optical-density
    directions; the 1st and 99th percentile angles give the two stains. See the
    module description for the brightness and tissue checks.

    Attributes:
        stain_matrix_target (np.ndarray or None):
            2 x 3 optical-density vectors of the target, hematoxylin first;
            ``None`` until fitted or loaded.

    References:
        Macenko *et al.*, "A method for normalizing histology slides for
        quantitative analysis", ISBI 2009.

    Examples:
        >>> normalizer = MacenkoNormalizer().fit(target)  # doctest: +SKIP
        >>> normalizer.save_weights("macenko_weights.npz")  # doctest: +SKIP
        >>> recolored = normalizer.transform(image)  # doctest: +SKIP

    """

    method = "macenko"


class VahadaneNormalizer(_StainMatrixNormalizer):
    """Separate hematoxylin and eosin by sparse dictionary learning.

    Slower than Macenko. TIAToolbox logs a warning on every use because the
    result changed with scikit-learn 0.23; compare it with Macenko on your own
    slides before relying on it.

    Attributes:
        stain_matrix_target (np.ndarray or None):
            2 x 3 optical-density vectors of the target; ``None`` until
            fitted or loaded. The first row is meant to be hematoxylin but can
            be a mix of both stains; check it with `target_stains`.

    References:
        Vahadane *et al.*, "Structure-Preserving Color Normalization and Sparse
        Stain Separation for Histological Images", IEEE TMI 35(8), 2016.

    Examples:
        >>> normalizer = VahadaneNormalizer().fit(target)  # doctest: +SKIP
        >>> recolored = normalizer.transform(image)  # doctest: +SKIP

    """

    method = "vahadane"


_NORMALIZERS = {
    cls.method: cls for cls in (ReinhardNormalizer, MacenkoNormalizer, VahadaneNormalizer)
}


def get_normalizer(name: str) -> Union[ReinhardNormalizer, MacenkoNormalizer, VahadaneNormalizer]:
    """Create an unfitted normalizer from the name of its method.

    Args:
        name (str):
            ``"reinhard"``, ``"macenko"`` or ``"vahadane"``, in any case.

    Returns:
        ReinhardNormalizer or MacenkoNormalizer or VahadaneNormalizer:
            New normalizer; call ``fit`` or ``load_weights`` before
            ``transform``.

    Raises:
        ConfigurationError:
            If ``name`` is not one of the three methods.
        DependencyError:
            If TIAToolbox cannot be imported.

    Examples:
        >>> normalizer = get_normalizer("macenko")  # doctest: +SKIP

    """
    if name.lower() not in _NORMALIZERS:
        raise ConfigurationError(
            f"Unknown normalisation type '{name}'. Choose from: {sorted(_NORMALIZERS)}"
        )
    return _NORMALIZERS[name.lower()]()
