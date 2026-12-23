"""Geometry helpers shared by registration, tissue detection and figures.

Contour ordering, two-step resizing, reference-to-target coordinate mapping,
the choice of a crop that shows tissue, and scale bars. Every function is
stateless. Heavy imports happen inside the functions, so importing this module
is cheap.

"""

from __future__ import annotations

from typing import Any, Callable

from rocqipath._internal.logging import logger
from rocqipath.tools.tissue.masks import pil_brightness_saturation_fraction

#: Gap between corner crops and the image edge, as a fraction of the image size.
EDGE_MARGIN = 0.05
#: Tissue fraction at which `region_bbox` accepts a crop without searching on.
REGION_TISSUE_THRESHOLD = 0.50
#: How far `region_bbox` searches from the anchor, as a fraction of the image size.
REGION_SEARCH_RADIUS_FRAC = 0.25
#: Spacing of the searched positions, as a fraction of the image size.
REGION_SEARCH_STEP_FRAC = 0.02
#: Side in pixels of the thumbnail on which tissue is measured.
REGION_THUMB_SIZE = 64
#: Pixels at least this bright (0 to 255) count as background.
TISSUE_BRIGHTNESS_THRESHOLD = 220
#: Pixels with less colour saturation (0 to 1) count as background.
TISSUE_SATURATION_THRESHOLD = 0.05


def resize_twostep(image: Any, out_size: int) -> Any:
    """Downsample with BOX followed by LANCZOS to minimize aliasing.

    Args:
        image (Any):
            PIL image to resize.
        out_size (int):
            Side of the square output, in pixels. The aspect ratio is not kept.

    Returns:
        Any:
            The resized image, or ``image`` itself when it is already ``out_size``
            square.

    """
    from PIL import Image

    if image.size == (out_size, out_size):
        return image
    width, height = image.size
    if width > 2 * out_size and height > 2 * out_size:
        image = image.resize((2 * out_size, 2 * out_size), Image.Resampling.BOX)
    return image.resize((out_size, out_size), Image.Resampling.LANCZOS)


def sort_contours_spatially(contours: list[Any]) -> list[Any]:
    """Sort OpenCV contours top-to-bottom and left-to-right within rows.

    Args:
        contours (list[Any]):
            OpenCV contours. Centroids within half the mean box height of each other
            count as one row.

    Returns:
        list[Any]:
            The same contours in reading order; an empty list for no contours.

    """
    import cv2

    if not contours:
        return []
    boxes = [cv2.boundingRect(contour) for contour in contours]
    centroids = [(x + width // 2, y + height // 2) for x, y, width, height in boxes]
    average_height = sum(box[3] for box in boxes) / len(boxes)
    row_tolerance = average_height * 0.5
    items = sorted(zip(contours, centroids, boxes), key=lambda item: item[1][1])
    rows: list[list[Any]] = []
    current_row = [items[0]]
    for item in items[1:]:
        if abs(item[1][1] - current_row[-1][1][1]) < row_tolerance:
            current_row.append(item)
        else:
            rows.append(current_row)
            current_row = [item]
    if current_row:
        rows.append(current_row)
    result: list[Any] = []
    for row in rows:
        row.sort(key=lambda item: item[1][0])
        result.extend(item[0] for item in row)
    return result


def transform_coords(registrar: Any, x: int, y: int) -> tuple[int | None, int | None]:
    """Map a base-level reference coordinate into the target slide.

    Args:
        registrar (Any):
            A registered ``WSIRegistrar`` (VALIS or TIAToolbox backend).
        x (int):
            Column in the reference slide, base-level pixels.
        y (int):
            Row in the reference slide, base-level pixels.

    Returns:
        tuple[int | None, int | None]:
            ``(x, y)`` in the target slide, rounded to whole pixels, or ``(None, None)`` when the registrar
            has no usable transform or the VALIS warp fails.

    """
    import cv2
    import numpy as np

    if registrar.method == "valis" and registrar._slide_ref_valis is not None:
        try:
            coordinates = np.array([[x, y]], dtype=float)
            warped = registrar._slide_ref_valis.warp_xy_from_to(
                coordinates,
                registrar._slide_tgt_valis,
                non_rigid=getattr(registrar, "transforms", "all") == "all",
            )
            return round(float(warped[0, 0])), round(float(warped[0, 1]))
        except Exception as exc:
            logger.warning(f"[WARN] warp_xy_from_to failed at ({x},{y}): {exc}")
            return None, None
    if registrar.method == "tia" and registrar.thumb_matrix is not None:
        scales = (
            registrar.ref_thumb_scale_x,
            registrar.ref_thumb_scale_y,
            registrar.tgt_thumb_scale_x,
            registrar.tgt_thumb_scale_y,
        )
        if any(value is None or value <= 0 for value in scales):
            return None, None
        point = np.array(
            [[[x / registrar.ref_thumb_scale_x, y / registrar.ref_thumb_scale_y]]],
            dtype=np.float32,
        )
        transformed = cv2.perspectiveTransform(point, registrar.thumb_matrix)
        return (
            round(float(transformed[0, 0, 0] * registrar.tgt_thumb_scale_x)),
            round(float(transformed[0, 0, 1] * registrar.tgt_thumb_scale_y)),
        )
    return None, None


def region_tissue_fraction(image: Any, bbox: tuple[int, int, int, int]) -> float:
    """Return the comparison workflow's brightness-and-saturation tissue fraction.

    Args:
        image (Any):
            PIL image to measure.
        bbox (tuple[int, int, int, int]):
            ``(left, top, right, bottom)`` crop box in image pixels.

    Returns:
        float:
            Fraction of thumbnail pixels in ``bbox`` that pass the brightness and
            saturation tissue thresholds.

    """
    return pil_brightness_saturation_fraction(
        image,
        bbox,
        thumbnail_size=REGION_THUMB_SIZE,
        brightness_threshold=TISSUE_BRIGHTNESS_THRESHOLD,
        saturation_threshold=TISSUE_SATURATION_THRESHOLD,
    )


def region_bbox(
    width: int,
    height: int,
    size: int,
    region: str,
    image: Any | None = None,
    *,
    tissue_fraction_fn: Callable[[Any, tuple[int, int, int, int]], float] = region_tissue_fraction,
    tissue_threshold: float = REGION_TISSUE_THRESHOLD,
    edge_margin: float = EDGE_MARGIN,
    search_radius_fraction: float = REGION_SEARCH_RADIUS_FRAC,
    search_step_fraction: float = REGION_SEARCH_STEP_FRAC,
) -> tuple[int, int, int, int]:
    """Return the first qualifying tissue crop near a named image anchor.

    Args:
        width (int):
            Image width in pixels.
        height (int):
            Image height in pixels.
        size (int):
            Side of the square crop in pixels.
        region (str):
            Anchor: ``center``, ``top_left``, ``top_right``, ``bottom_left`` or
            ``bottom_right``.
        image (Any | None):
            Image to search for tissue. ``None`` skips the search and returns the
            crop at the anchor.
        tissue_fraction_fn (Callable[[Any, tuple[int, int, int, int]], float]):
            Function ``(image, bbox) -> fraction`` used to score each candidate
            crop.
        tissue_threshold (float):
            First candidate (nearest the anchor) at or above this fraction is
            accepted.
        edge_margin (float):
            Distance of the corner anchors from the image edges, as a fraction of
            the image size.
        search_radius_fraction (float):
            How far from the anchor to search, as a fraction of the image size.
        search_step_fraction (float):
            Spacing of candidate positions, as a fraction of the image size.

    Returns:
        tuple[int, int, int, int]:
            ``(left, top, right, bottom)`` of the first crop that reaches
            ``tissue_threshold``, else the best-scoring crop (a warning is logged).
            Smaller than ``size`` when the image is.

    Raises:
        ValueError:
            Unknown ``region``.

    """

    def clamp(left: int, top: int) -> tuple[int, int, int, int]:
        """Shift a ``size`` square at ``(left, top)`` so it lies inside the image.

        Args:
            left (int):
                Wanted left edge; may lie outside the image.
            top (int):
                Wanted top edge; may lie outside the image.

        Returns:
            tuple[int, int, int, int]:
                ``(left, top, right, bottom)`` shifted (not resized) to lie inside the
                image.

        """
        right = min(width, left + size)
        bottom = min(height, top + size)
        left = max(0, right - size)
        top = max(0, bottom - size)
        return left, top, right, bottom

    margin_x = int(width * edge_margin)
    margin_y = int(height * edge_margin)
    half = size // 2
    anchors = {
        "center": (width // 2, height // 2),
        "top_left": (margin_x + half, margin_y + half),
        "top_right": (width - margin_x - half, margin_y + half),
        "bottom_left": (margin_x + half, height - margin_y - half),
        "bottom_right": (width - margin_x - half, height - margin_y - half),
    }
    if region not in anchors:
        raise ValueError(f"Unknown region '{region}'. Valid choices: {list(anchors)}")
    center_x, center_y = anchors[region]
    nominal = clamp(center_x - half, center_y - half)
    if image is None:
        return nominal
    direction_map = {
        "center": [
            (+1, 0),
            (-1, 0),
            (0, +1),
            (0, -1),
            (+1, +1),
            (-1, +1),
            (+1, -1),
            (-1, -1),
        ],
        "top_left": [(+1, +1)],
        "top_right": [(-1, +1)],
        "bottom_left": [(+1, -1)],
        "bottom_right": [(-1, -1)],
    }
    step_x = max(1, int(width * search_step_fraction))
    step_y = max(1, int(height * search_step_fraction))
    max_dx = int(width * search_radius_fraction)
    max_dy = int(height * search_radius_fraction)
    seen: set[tuple[int, int, int, int]] = set()
    candidates: list[tuple[float, tuple[int, int, int, int]]] = []
    for dx_sign, dy_sign in direction_map[region]:
        dx = 0
        while dx <= max_dx:
            dy = 0
            while dy <= max_dy:
                candidate_x = center_x + dx_sign * dx
                candidate_y = center_y + dy_sign * dy
                bbox = clamp(candidate_x - half, candidate_y - half)
                if bbox not in seen:
                    seen.add(bbox)
                    candidates.append(((dx**2 + dy**2) ** 0.5, bbox))
                dy += step_y
            dx += step_x
    candidates.sort(key=lambda item: item[0])
    best_fraction = -1.0
    best_bbox = nominal
    for _distance, bbox in candidates:
        fraction = tissue_fraction_fn(image, bbox)
        if fraction > best_fraction:
            best_fraction = fraction
            best_bbox = bbox
        if fraction >= tissue_threshold:
            logger.debug(f"[{region}] accepted at tissue={fraction:.1%}  bbox={bbox}")
            return bbox
    logger.warning(
        f"[{region}] No crop reached {tissue_threshold:.0%} tissue "
        f"({len(candidates)} positions searched, best={best_fraction:.1%}). "
        f"Using the best one; it may be mostly background."
    )
    return best_bbox


def add_scale_bar(
    image: Any,
    microns: float,
    microns_per_pixel: float,
    location: str = "bottom_left",
    thickness: int | None = None,
) -> Any:
    """Draw a labelled scale bar on a copy of a PIL image.

    The bar's length always equals its label. When the requested length would be
    shorter than 20 px or longer than 40 % of the image width, the nearest
    round length (1, 2 or 5 times a power of ten) that fits is drawn and
    labelled instead. The label is centered under the bar, or moved sideways
    where it would leave the image.

    Args:
        image (Any):
            PIL image to annotate; it is not modified.
        microns (float):
            Wanted bar length in micrometres.
        microns_per_pixel (float):
            Pixel size of ``image`` in micrometres.
        location (str):
            Corner: ``bottom_left``, ``bottom_right``, ``top_left`` or
            ``top_right``. Unknown values fall back to ``bottom_left``.
        thickness (int | None):
            Line width in pixels; ``None`` uses 0.6% of the image width (at least
            2).

    Returns:
        Any:
            A new RGB image with the bar and its label on a dark box.

    Examples:
        >>> from PIL import Image
        >>> crop = Image.new("RGB", (1000, 1000), (180, 90, 130))
        >>> add_scale_bar(crop, 100, 0.5).size  # a 200 px bar labelled 100 um
        (1000, 1000)

    """
    from PIL import Image, ImageDraw, ImageFont

    if thickness is None:
        thickness = max(2, int(image.width * 0.006))
    longest = image.width * 0.40
    shortest = min(20, longest / 3)
    if not shortest <= microns / microns_per_pixel <= longest:
        # Steps of 1-2-5 are at most 2.5 apart, so at least one always fits.
        lengths = [step * 10.0**power for power in range(-4, 7) for step in (1, 2, 5)]
        fitting = [n for n in lengths if shortest <= n / microns_per_pixel <= longest]
        microns = min(fitting, key=lambda length: abs(length - microns))
    bar_length_px = int(microns / microns_per_pixel)
    font_size = max(28, int(image.width * 0.055))
    margin = max(15, int(image.width * 0.03))
    tick_height = thickness * 3
    vertical_space = tick_height + font_size + 30
    locations = {
        "bottom_left": lambda width, height: (
            margin,
            height - margin - vertical_space,
        ),
        "bottom_right": lambda width, height: (
            width - margin - bar_length_px,
            height - margin - vertical_space,
        ),
        "top_left": lambda _width, _height: (margin, margin),
        "top_right": lambda width, _height: (
            width - margin - bar_length_px,
            margin,
        ),
    }
    if location not in locations:
        location = "bottom_left"
    x, y = locations[location](image.width, image.height)
    x = max(0, min(x, image.width - bar_length_px))
    y = max(0, min(y, image.height - vertical_space))
    annotated = image.copy().convert("RGBA")
    draw = ImageDraw.Draw(annotated)
    draw.line(
        [(x, y), (x + bar_length_px, y)],
        fill=(255, 255, 255, 255),
        width=thickness,
    )
    draw.line(
        [(x, y - tick_height // 2), (x, y + tick_height // 2)],
        fill=(255, 255, 255, 255),
        width=thickness,
    )
    draw.line(
        [
            (x + bar_length_px, y - tick_height // 2),
            (x + bar_length_px, y + tick_height // 2),
        ],
        fill=(255, 255, 255, 255),
        width=thickness,
    )
    label_text = f"{microns:.10g} µm"
    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            font_size,
        )
    except (OSError, IOError):
        font = ImageFont.load_default(font_size)
    text_bbox = draw.textbbox((0, 0), label_text, font=font)
    text_width = text_bbox[2] - text_bbox[0]
    text_height = text_bbox[3] - text_bbox[1]
    padding_x = max(6, font_size // 5)
    text_x = x + (bar_length_px - text_width) // 2
    text_x = max(padding_x, min(text_x, image.width - text_width - padding_x))
    text_y = y + tick_height + 8
    padding_y = max(4, font_size // 8)
    background = Image.new("RGBA", annotated.size, (0, 0, 0, 0))
    background_draw = ImageDraw.Draw(background)
    background_draw.rectangle(
        [
            text_x - padding_x,
            text_y - padding_y,
            text_x + text_width + padding_x,
            text_y + text_height + padding_y,
        ],
        fill=(0, 0, 0, 210),
    )
    annotated = Image.alpha_composite(annotated, background)
    draw = ImageDraw.Draw(annotated)
    draw.text(
        (text_x, text_y),
        label_text,
        font=font,
        fill=(255, 255, 255, 255),
    )
    return annotated.convert("RGB")


__all__ = [
    "add_scale_bar",
    "region_bbox",
    "resize_twostep",
    "sort_contours_spatially",
    "region_tissue_fraction",
    "transform_coords",
]
