"""Find tissue with a TIAToolbox segmentation model.

An alternative to the Otsu threshold in `rocqipath.tools.tissue.detection`, for
slides with pen marks, smears or very pale tissue. Needs the ``semantic``
extra; the model weights are downloaded on first use.

1. `semantic_mask` runs the model at 2 um per pixel and returns a tissue mask at
   8 um per pixel;
2. `semantic_regions` turns every connected piece of that mask into a box, and
   for TMA slides refuses pieces that are not shaped like a core.

The physical size of a pixel decides how the slide is scaled for the model, so
it is taken from `rocqipath.io.slide.slide_calibration`, which rejects
implausible values. Boxes are fractions of the slide width and height.

References:
    Pocock, J. et al. "TIAToolbox as an end-to-end library for advanced tissue
    image analytics." Communications Medicine 2 (2022): 120.

"""

from __future__ import annotations

import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from rocqipath.io.slide import slide_calibration


def _semantic_imports() -> tuple[Any, Any, Any]:
    """Import the optional model stack.

    Returns:
        tuple:
            The ``zarr`` module and TIAToolbox's ``IOSegmentorConfig`` and
            ``SemanticSegmentor`` classes.

    Raises:
        ImportError:
            If the ``semantic`` extra is not installed.

    """
    try:
        import zarr
        from tiatoolbox.models import IOSegmentorConfig
        from tiatoolbox.models.engine.semantic_segmentor import SemanticSegmentor
    except (ImportError, OSError) as exc:
        raise ImportError(
            "Semantic tissue detection requires 'rocqipath[extraction,semantic]'."
        ) from exc
    return zarr, IOSegmentorConfig, SemanticSegmentor


def _resolve_device(device: str) -> str:
    """Turn ``"auto"``, ``"cpu"`` or ``"cuda"`` into the device torch should use.

    Args:
        device (str):
            Requested device; ``"auto"`` picks CUDA when torch can see a GPU.

    Returns:
        str:
            ``"cuda"`` or ``"cpu"``.

    Raises:
        RuntimeError:
            If ``"cuda"`` is requested but torch sees no GPU.

    """
    if device not in ("auto", "cuda"):
        return "cpu"
    import torch

    if torch.cuda.is_available():
        return "cuda"
    if device == "cuda":
        raise RuntimeError("CUDA was requested but torch.cuda.is_available() is false")
    return "cpu"


@lru_cache(maxsize=2)
def _segmentor(model: str, weights: str | None, device: str, batch_size: int, workers: int) -> Any:
    """Load the model once and reuse it for every slide of a batch.

    Args:
        model (str):
            TIAToolbox model name.
        weights (str or None):
            Local weights file; ``None`` downloads the published ones.
        device (str):
            ``"auto"``, ``"cpu"`` or ``"cuda"``.
        batch_size (int):
            Tiles per inference batch.
        workers (int):
            Data-loader processes.

    Returns:
        SemanticSegmentor:
            The engine, kept for the last two settings used.

    Raises:
        FileNotFoundError:
            If ``weights`` does not exist.

    """
    if weights is not None and not Path(weights).is_file():
        raise FileNotFoundError(f"Semantic model weights not found: {weights}")
    _zarr, _config, segmentor_type = _semantic_imports()
    return segmentor_type(
        model=model,
        weights=weights,
        device=_resolve_device(device),
        batch_size=batch_size,
        num_workers=workers,
    )


def _prediction_array(group: Any) -> Any:
    """Find the prediction in TIAToolbox's Zarr output.

    Array names differ between TIAToolbox versions, so known names are tried
    first and any array after that.

    Args:
        group (Any):
            Opened Zarr array or group.

    Returns:
        Any:
            The Zarr array, or ``None`` when there is none.

    """
    if hasattr(group, "shape") and not hasattr(group, "keys"):
        return group
    if not hasattr(group, "keys"):
        return None
    preferred = {"prediction", "predictions", "probabilities", "labels", "segmentation"}
    for key in group.keys():
        item = group[key]
        if hasattr(item, "shape") and key.lower() in preferred:
            return item
    for key in group.keys():
        item = group[key]
        if hasattr(item, "shape"):
            return item
        found = _prediction_array(item)
        if found is not None:
            return found
    return None


def _labels(prediction: np.ndarray) -> np.ndarray:
    """Convert class probabilities or labels to a two-dimensional label map.

    Args:
        prediction (np.ndarray):
            Label map, or probabilities with up to ten classes on the first or
            last axis.

    Returns:
        np.ndarray:
            Class index per pixel, shape ``(height, width)``.

    Raises:
        ValueError:
            If the shape fits neither form.

    """
    prediction = np.squeeze(prediction)
    if prediction.ndim == 2:
        return prediction
    if prediction.ndim == 3 and 1 < prediction.shape[-1] <= 10:
        return np.argmax(prediction, axis=-1)
    if prediction.ndim == 3 and 1 < prediction.shape[0] <= 10:
        return np.argmax(prediction, axis=0)
    raise ValueError(f"Unexpected TIAToolbox prediction shape: {prediction.shape}")


def _native_mpp(path: Path, cfg: Any) -> tuple[float, float]:
    """Return the level-0 pixel size the model input is scaled with.

    Args:
        path (Path):
            Slide file.
        cfg (Any):
            ``semantic_source_mpp`` wins when set. Otherwise the slide's own
            pixel size is used if it is plausible for its magnification, and
            the size implied by the magnification if not.

    Returns:
        tuple[float, float]:
            Micrometres per pixel along x and y.

    """
    if cfg.semantic_source_mpp is not None:
        return float(cfg.semantic_source_mpp), float(cfg.semantic_source_mpp)
    calibration = slide_calibration(path, cfg.source_magnification)
    return calibration.mpp_x, calibration.mpp_y


def semantic_mask(path: Path, cfg: Any) -> np.ndarray:
    """Run TIAToolbox and return a lightly cleaned boolean tissue mask.

    Args:
        path (Path):
            Slide to segment.
        cfg (Any):
            Settings providing the ``semantic_*`` model, weights, device, batch and
            source-MPP fields.

    Returns:
        np.ndarray:
            Boolean tissue mask at 8 µm/px, after a 5 px morphological opening
            that removes specks and thin bridges.

    Raises:
        ImportError:
            If the ``semantic`` extra is not installed.
        ValueError:
            If neither the settings nor the slide tell the pixel size.
        RuntimeError:
            If no prediction is found in the TIAToolbox output.

    """
    zarr, config_type, _segmentor_type = _semantic_imports()
    segmentor = _segmentor(
        cfg.semantic_model,
        cfg.semantic_weights_path,
        cfg.semantic_device,
        cfg.semantic_batch_size,
        cfg.semantic_num_workers,
    )
    ioconfig = config_type(
        input_resolutions=[{"units": "mpp", "resolution": 2.0}],
        output_resolutions=[{"units": "mpp", "resolution": 2.0}],
        patch_input_shape=(1024, 1024),
        patch_output_shape=(512, 512),
        stride_shape=(256, 256),
        save_resolution={"units": "mpp", "resolution": 8.0},
    )
    mpp = _native_mpp(path, cfg)
    with tempfile.TemporaryDirectory(prefix="rocqipath_semantic_") as directory:
        output_dir = Path(directory)
        result = segmentor.run(
            images=[path],
            ioconfig=ioconfig,
            patch_mode=False,
            auto_get_mask=False,
            wsireader_kwargs={"mpp": mpp},
            save_dir=output_dir,
            overwrite=True,
            output_type="zarr",
            return_probabilities=True,
        )
        candidates = sorted(output_dir.rglob("*.zarr"))
        if not candidates:
            values = list(result.values()) if isinstance(result, dict) else result
            if not isinstance(values, (list, tuple)):
                values = [values]
            candidates = [Path(value) for value in values if isinstance(value, (str, Path))]
        if not candidates:
            raise RuntimeError("Could not locate TIAToolbox Zarr prediction output")
        array = _prediction_array(zarr.open(str(candidates[0]), mode="r"))
        if array is None:
            raise RuntimeError("Could not locate a prediction array in TIAToolbox output")
        mask = _labels(np.asarray(array)) == 1

    binary = mask.astype(np.uint8)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
    return binary.astype(bool)


def semantic_regions(
    path: Path, cfg: Any, *, strict_circles: bool = False
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Box every piece of tissue found by the model.

    Each box also carries ``polygon_relative`` (simplified outline in relative
    slide coordinates) and ``_component_mask`` (exact component pixels inside
    the box, uint8 0/255), used to whiten the background of saved regions, and
    its ``circularity``, ``aspect_ratio``, ``solidity`` and ``relative_area``.

    Args:
        path (Path):
            Slide to segment.
        cfg (Any):
            Settings providing ``min_area_fraction``, the ``semantic_*`` fields
            and, for ``strict_circles``, the shape limits of a TMA config.
        strict_circles (bool):
            Refuse candidates that are not round, compact and of typical size,
            or that touch the edge of the slide.

    Returns:
        tuple:
            ``(accepted, rejected)``. Accepted boxes are sorted from top to
            bottom, then left to right. Each rejected entry holds the ``box``
            and the ``reasons``.

    """
    mask = semantic_mask(path, cfg)
    height, width = mask.shape
    contours, _hierarchy = cv2.findContours(
        mask.astype(np.uint8) * 255,
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_NONE,
    )
    # External contour points lie on their component's pixels, so labels at a
    # contour point identify the exact component (holes kept, neighbours excluded).
    _count, labels = cv2.connectedComponents(mask.astype(np.uint8), connectivity=8)
    min_area = height * width * cfg.min_area_fraction
    candidates = [contour for contour in contours if cv2.contourArea(contour) >= min_area]
    median_area = float(np.median([cv2.contourArea(c) for c in candidates])) if candidates else 0.0
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for contour in candidates:
        area = float(cv2.contourArea(contour))
        perimeter = float(cv2.arcLength(contour, True))
        x, y, box_width, box_height = cv2.boundingRect(contour)
        hull_area = float(cv2.contourArea(cv2.convexHull(contour)))
        metrics = {
            "circularity": float((4 * np.pi * area / perimeter**2) if perimeter else 0.0),
            "aspect_ratio": float(min(box_width, box_height) / max(box_width, box_height)),
            "solidity": float(area / hull_area if hull_area else 0.0),
            "relative_area": float(area / median_area if median_area else 0.0),
        }
        px, py = contour[0][0]
        component_mask = (labels[y : y + box_height, x : x + box_width] == labels[py, px]).astype(
            np.uint8
        ) * 255
        simplified = cv2.approxPolyDP(contour, max(0.5, perimeter * 0.001), True)
        box = {
            "rx": x / width,
            "ry": y / height,
            "rw": box_width / width,
            "rh": box_height / height,
            **metrics,
            "polygon_relative": [
                [float(point[0][0] / width), float(point[0][1] / height)] for point in simplified
            ],
            "_component_mask": component_mask,
        }
        reasons = []
        if strict_circles:
            limits = (
                ("circularity", cfg.min_circularity),
                ("aspect_ratio", cfg.min_aspect_ratio),
                ("solidity", cfg.min_solidity),
            )
            reasons.extend(name for name, limit in limits if metrics[name] < limit)
            if not cfg.min_relative_area <= metrics["relative_area"] <= cfg.max_relative_area:
                reasons.append("relative_area")
            if x == 0 or y == 0 or x + box_width == width or y + box_height == height:
                reasons.append("touches_border")
        if reasons:
            box.pop("_component_mask")  # rejected boxes are written to JSON
            rejected.append({"box": box, "reasons": reasons})
        else:
            accepted.append(box)

    accepted.sort(key=lambda box: (box["ry"], box["rx"]))
    rejected.sort(key=lambda item: (item["box"]["ry"], item["box"]["rx"]))
    return accepted, rejected


__all__ = ["semantic_mask", "semantic_regions"]
