"""Plain-text console and progress helpers.

Used by the workflows that report to the terminal directly; everything else
goes through `rocqipath._internal.logging`. Messages are plain ``print`` calls,
so they also read well in notebooks and log files. Errors go to
stderr, and so do warnings once `rocqipath.set_log_level` was called.

"""

from __future__ import annotations

import sys
from typing import Any, Iterable, Sequence

from rocqipath._internal.logging import warnings_shown

__all__ = [
    "print_banner",
    "print_counts",
    "print_done",
    "print_error",
    "print_info",
    "print_section",
    "print_step",
    "print_summary_table",
    "print_warn",
    "track",
]

_banner_printed = False


def print_banner() -> None:
    """Print the application name once per process."""
    global _banner_printed
    if _banner_printed:
        return
    _banner_printed = True
    print("\nRocqiPath\n" + "=" * 72)


def print_section(title: str) -> None:
    """Print a section heading.

    Args:
        title (str):
            Heading text; it is underlined with dashes of the same length.

    """
    print(f"\n{title}\n" + "-" * len(title))


def print_step(label: str, message: str) -> None:
    """Print a labelled pipeline step.

    Args:
        label (str):
            Short step name shown in brackets, e.g. ``RUN``.
        message (str):
            Text after the label.

    """
    print(f"- [{label}] {message}")


def print_done(message: str) -> None:
    """Print a success message.

    Args:
        message (str):
            Text to print.

    """
    print(f"OK: {message}")


def print_warn(message: str) -> None:
    """Print a warning message to stderr, unless warnings are hidden (the default).

    Args:
        message (str):
            Text to print to stderr.

    """
    if warnings_shown():
        print(f"WARNING: {message}", file=sys.stderr)


def print_error(message: str) -> None:
    """Print an error message to stderr.

    Args:
        message (str):
            Text to print to stderr.

    """
    print(f"ERROR: {message}", file=sys.stderr)


def print_info(message: str) -> None:
    """Print an informational message.

    Args:
        message (str):
            Text to print.

    """
    print(f"INFO: {message}")


def print_counts(ok: int, fail: int, label: str) -> None:
    """Print successful and failed item counts.

    Args:
        ok (int):
            Number of items that succeeded.
        fail (int):
            Number of items that failed.
        label (str):
            Prefix such as the batch name.

    """
    print(f"{label}: {ok} ok, {fail} failed")


def print_summary_table(
    rows: Sequence[tuple[str, Any]],
    title: str = "Summary",
) -> None:
    """Print a two-column plain-text summary; floats show four decimals.

    Args:
        rows (Sequence[tuple[str, Any]]):
            ``(key, value)`` pairs, one per printed row.
        title (str):
            Section heading printed above the table.

    """
    rendered = [
        (str(key), f"{value:.4f}" if isinstance(value, float) else str(value))
        for key, value in rows
    ]
    key_width = max([len("Field"), *(len(key) for key, _ in rendered)])
    print_section(title)
    print(f"{'Field'.ljust(key_width)}  Value")
    print(f"{'-' * key_width}  -----")
    for key, value in rendered:
        print(f"{key.ljust(key_width)}  {value}")


def track(
    iterable: Iterable,
    description: str = "Processing...",
) -> Iterable:
    """Wrap an iterable in a tqdm progress bar.

    Args:
        iterable (Iterable):
            Items to iterate over.
        description (str):
            Label shown on the progress bar.

    Returns:
        Iterable:
            A tqdm progress bar over ``iterable``, or ``iterable`` itself when tqdm
            is not installed.

    """
    try:
        from tqdm.auto import tqdm
    except ImportError:
        return iterable
    return tqdm(iterable, desc=description)
