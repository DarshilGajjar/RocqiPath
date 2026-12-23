"""Small checks shared by the config classes and the slide information views.

Each validator raises with a message naming the setting, so a bad value stops a
run before any slide is opened.

"""

from __future__ import annotations

from typing import Any, Type


def require(
    condition: bool,
    message: str,
    *,
    exception_type: Type[Exception] = ValueError,
) -> None:
    """Raise ``exception_type`` with ``message`` unless ``condition`` holds.

    Args:
        condition (bool):
            Check that must be true.
        message (str):
            Error message when it is not.
        exception_type (Type[Exception]):
            Exception class to raise.

    """
    if not condition:
        raise exception_type(message)


def validate_positive(
    value: float,
    *,
    name: str,
    message: str | None = None,
    exception_type: Type[Exception] = ValueError,
) -> float:
    """Return ``value`` if it is above zero, else raise.

    Args:
        value (float):
            Number to check.
        name (str):
            Name used in the default message ``<name> must be > 0``.
        message (str | None):
            Replaces the default message.
        exception_type (Type[Exception]):
            Exception class to raise.

    Returns:
        float:
            ``value`` unchanged.

    """
    require(
        value > 0,
        message or f"{name} must be > 0",
        exception_type=exception_type,
    )
    return value


def validate_fraction(
    value: float,
    *,
    name: str,
    message: str | None = None,
    exception_type: Type[Exception] = ValueError,
) -> float:
    """Return ``value`` if it lies in ``[0, 1]``, else raise.

    Args:
        value (float):
            Number to check; 0 and 1 are allowed.
        name (str):
            Name used in the default message ``<name> must be in [0, 1]``.
        message (str | None):
            Replaces the default message.
        exception_type (Type[Exception]):
            Exception class to raise.

    Returns:
        float:
            ``value`` unchanged.

    """
    require(
        0.0 <= value <= 1.0,
        message or f"{name} must be in [0, 1]",
        exception_type=exception_type,
    )
    return value


def recorded_mpp(properties: Any) -> float | None:
    """Return the level-0 pixel size a slide file records, if it is believable.

    Files saved without a resolution read as 1000 um/px. No scanner writes more
    than 20 um/px at full resolution (that would be a 0.5x objective), so larger
    values count as missing.

    Args:
        properties (Mapping[str, str]):
            OpenSlide properties of the slide.

    Returns:
        float | None:
            Micrometres per pixel, or ``None`` when absent or not believable.

    """
    try:
        value = float(properties.get("openslide.mpp-x", ""))
    except ValueError:
        return None
    return value if 0 < value <= 20 else None


__all__ = [
    "recorded_mpp",
    "validate_fraction",
    "validate_positive",
    "require",
]
