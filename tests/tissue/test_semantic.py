"""Focused coverage for optional semantic tissue-region geometry."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from rocqipath.extraction.config import ExtractTMAConfig, ExtractTissueConfig

from rocqipath.tissue import semantic


def test_otsu_remains_the_default_detector() -> None:
    """Preserve the existing extraction behavior unless explicitly changed."""
    assert ExtractTissueConfig().detector == "otsu"
    assert ExtractTMAConfig().detector == "otsu"


def test_semantic_config_rejects_invalid_runtime_values() -> None:
    """Fail configuration mistakes before model inference begins."""
    with pytest.raises(ValueError, match="semantic_batch_size must be >= 1"):
        ExtractTissueConfig(semantic_batch_size=0)
    with pytest.raises(ValueError, match="min_relative_area cannot exceed max_relative_area"):
        ExtractTMAConfig(min_relative_area=1.1, max_relative_area=0.9)


def test_semantic_tma_geometry_accepts_round_cores_and_records_rejections(
    monkeypatch,
) -> None:
    """Use semantic contours but retain only strict circular TMA candidates."""
    canvas = np.zeros((300, 500), dtype=np.uint8)
    for center in ((70, 80), (190, 80), (310, 80)):
        cv2.circle(canvas, center, 32, 1, thickness=cv2.FILLED)
    cv2.rectangle(canvas, (390, 45), (475, 90), 1, thickness=cv2.FILLED)
    cv2.circle(canvas, (20, 260), 30, 1, thickness=cv2.FILLED)
    mask = canvas.astype(bool)
    monkeypatch.setattr(semantic, "semantic_mask", lambda _path, _cfg: mask)

    cfg = ExtractTMAConfig(
        detector="semantic",
        min_area_fraction=0.001,
        min_circularity=0.80,
        min_aspect_ratio=0.90,
        min_solidity=0.95,
        min_relative_area=0.70,
        max_relative_area=1.30,
    )
    accepted, rejected = semantic.semantic_regions("slide.svs", cfg, strict_circles=True)

    assert len(accepted) == 3
    assert all(region["aspect_ratio"] >= 0.90 for region in accepted)
    assert len(rejected) == 2
    assert any("aspect_ratio" in item["reasons"] for item in rejected)
    assert any("touches_border" in item["reasons"] for item in rejected)


def test_semantic_wsi_keeps_irregular_tissue(monkeypatch) -> None:
    """Do not apply TMA shape gates to ordinary WSI tissue sections."""
    canvas = np.zeros((100, 150), dtype=np.uint8)
    points = np.array([[10, 10], [130, 20], [90, 45], [140, 80], [20, 90]])
    cv2.fillPoly(canvas, [points], 1)
    mask = canvas.astype(bool)
    monkeypatch.setattr(semantic, "semantic_mask", lambda _path, _cfg: mask)

    accepted, rejected = semantic.semantic_regions(
        "slide.svs",
        ExtractTissueConfig(detector="semantic", min_area_fraction=0.001),
    )

    assert len(accepted) == 1
    assert rejected == []


def test_semantic_component_mask_keeps_holes_and_excludes_neighbours(monkeypatch) -> None:
    """Each box's mask is its own component only, with internal holes kept."""
    canvas = np.zeros((120, 160), dtype=np.uint8)
    cv2.rectangle(canvas, (10, 10), (90, 90), 1, thickness=cv2.FILLED)
    cv2.rectangle(canvas, (40, 40), (60, 60), 0, thickness=cv2.FILLED)  # hole
    cv2.rectangle(canvas, (30, 30), (34, 34), 0, thickness=cv2.FILLED)
    cv2.circle(canvas, (120, 60), 25, 1, thickness=cv2.FILLED)
    # A neighbour whose pixels fall inside the big square's bounding box.
    cv2.rectangle(canvas, (45, 45), (55, 55), 1, thickness=cv2.FILLED)
    monkeypatch.setattr(semantic, "semantic_mask", lambda _path, _cfg: canvas.astype(bool))

    accepted, rejected = semantic.semantic_regions(
        "slide.svs", ExtractTissueConfig(detector="semantic", min_area_fraction=0.001)
    )

    big = max(accepted, key=lambda box: box["rw"])
    mask = big["_component_mask"]
    assert mask.shape == (81, 81)
    assert mask[0, 0] == 255 and mask[40, 40] == 0  # neighbour inside the hole excluded
    assert mask[20, 20] == 0  # small hole kept
    assert big["polygon_relative"]
    assert rejected == []


def test_apply_component_mask_whitens_outside_only() -> None:
    """Pixels inside the component pass through; everything else is white."""
    pyvips = pytest.importorskip("pyvips")
    from rocqipath.io.vips import apply_component_mask

    rgb = np.full((40, 40, 3), 37, dtype=np.uint8)
    region = pyvips.Image.new_from_memory(rgb.tobytes(), 40, 40, 3, "uchar")
    component = np.zeros((10, 10), dtype=np.uint8)
    component[:5, :] = 255

    out = apply_component_mask(region, component)
    pixels = np.ndarray(buffer=out.write_to_memory(), dtype=np.uint8, shape=(40, 40, 3))

    assert (pixels[:20] == 37).all()
    assert (pixels[20:] == 255).all()
