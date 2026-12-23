"""Read sample and stain names out of file names.

TMA extraction and alignment group slides by what their file names say:
``TMA01_HE.svs`` and ``TMA01_CD8.svs`` are two stains of sample ``TMA01``.
The helpers here find stain keywords, remove them to get the sample name, and
sort names so that ``s2`` comes before ``s10``. They only look at text; no file
is opened.

"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Pattern

DEFAULT_REFERENCE_NAME = "reference"
DEFAULT_MOVING_NAME = "moving"
DEFAULT_HE_KEYWORDS = ("hne", "h&e", "he")
DEFAULT_IHC_KEYWORDS = (
    "cd8",
    "cd31",
    "caix",
    "meca79",
    "cd3",
    "cd56",
    "cd68",
    "cd163",
    "mhc1",
    "pdl1",
)


def natural_sort_key(value: str | Path) -> list[tuple[int, int | str]]:
    """Return a case-insensitive natural-sort key for a path-like value.

    Args:
        value (str | Path):
            String or path to sort.

    Returns:
        list[tuple[int, int | str]]:
            Key that orders digit runs by value and text case-insensitively.

    """
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", str(value))
    ]


def build_filename_pattern(
    reference_name: str = DEFAULT_REFERENCE_NAME,
    moving_name: str = DEFAULT_MOVING_NAME,
) -> str:
    """Build the generalized ``<sample_id>_<role>.<ext>`` filename regex.

    Args:
        reference_name (str):
            Role token of reference slides.
        moving_name (str):
            Role token of moving slides.

    Returns:
        str:
            Regex source matching ``<sample_id>_<role>.<ext>`` with any number of
            extensions; role names are escaped.

    """
    return (
        r"^(?P<sample_id>.+?)_"
        rf"(?P<role>{re.escape(reference_name)}|{re.escape(moving_name)})"
        r"(?:\.[^.]+)+$"
    )


def parse_wsi_filename(filename: str, pattern: Pattern[str]) -> tuple[str, str] | None:
    """Parse a WSI basename into its sample identifier and lowercase role.

    Args:
        filename (str):
            File name or path; only the base name is matched.
        pattern (Pattern[str]):
            Compiled regex with ``sample_id`` and ``role`` groups.

    Returns:
        tuple[str, str] | None:
            ``(sample_id, role)`` with the role lowercased, or ``None`` when the
            name does not match.

    """
    match = pattern.match(Path(filename).name)
    if not match:
        return None
    return match.group("sample_id"), match.group("role").lower()


def stain_regex(keyword: str, *, separators: bool = False) -> str:
    """Build a regex that finds a stain keyword but not a longer marker name.

    A keyword ending in a digit may not be followed by another digit, so
    ``cd3`` does not match ``CD34``. A keyword of up to three letters may not
    touch other letters, so ``he`` does not match ``Cohen``. Two spellings of
    H&E are clear enough to touch the block name: ``hne`` with letters on one
    side only (``BlockAHnE``, not ``Schneider``), and a capital ``HE`` that ends
    the name, with or without a trailing number (``BlockAHE``, ``BlockAHE_2``).

    Args:
        keyword (str):
            Stain keyword, for example ``cd8``.
        separators (bool):
            Also match when punctuation or spaces are written differently, so
            that ``PD-L1`` matches ``pd_l1`` and ``PDL1``.

    Returns:
        str:
            Regex source; use it with ``re.IGNORECASE`` on a name without its
            extension.

    Examples:
        >>> bool(re.search(stain_regex("cd3"), "TMA01_CD34", re.IGNORECASE))
        False

    """
    body = (
        r"[\W_]*".join(re.escape(c) for c in keyword if c.isalnum())
        if separators
        else re.escape(keyword)
    )
    if keyword[-1:].isdigit():
        return rf"{body}(?!\d)"
    if keyword.lower() == "hne":
        return rf"(?:(?<![a-z]){body}|{body}(?![a-z]))"
    if keyword.isalpha() and len(keyword) <= 3:
        whole = rf"(?<![a-z]){body}(?![a-z])"
        return rf"(?:{whole}|(?-i:HE)(?=(?:[-_ ]\d+)?$))" if keyword.lower() == "he" else whole
    return body


def extract_sample_id(
    filename: str,
    extra_keywords: tuple[str, ...] = (),
    *,
    he_keywords: tuple[str, ...] = DEFAULT_HE_KEYWORDS,
    ihc_keywords: tuple[str, ...] = DEFAULT_IHC_KEYWORDS,
) -> str:
    """Strip known stain keywords from a filename and return its sample ID.

    Slides of one block share the ID, which is how their stains are paired.

    Args:
        filename (str):
            File name; its extension is dropped.
        extra_keywords (tuple[str, ...]):
            More stain keywords to strip besides the H&E and IHC defaults.
        he_keywords (tuple[str, ...]):
            H&E keywords to strip.
        ihc_keywords (tuple[str, ...]):
            IHC keywords to strip.

    Returns:
        str:
            The stem with every keyword (case-insensitive, longest first) removed
            and repeated underscores collapsed. Keywords are matched as in
            `stain_regex`.

    Examples:
        >>> extract_sample_id("TMA01_CD8.svs")
        'TMA01'

    """
    stem = Path(filename).stem
    all_keywords = sorted(
        he_keywords + ihc_keywords + extra_keywords,
        key=len,
        reverse=True,
    )
    pattern = "|".join(stain_regex(k, separators=k in extra_keywords) for k in all_keywords)
    cleaned = re.sub(rf"[-_]?(?:{pattern})[-_]?", "_", stem, flags=re.IGNORECASE)
    return re.sub(r"_+", "_", cleaned).strip("_")


__all__ = [
    "DEFAULT_HE_KEYWORDS",
    "DEFAULT_IHC_KEYWORDS",
    "DEFAULT_MOVING_NAME",
    "DEFAULT_REFERENCE_NAME",
    "build_filename_pattern",
    "extract_sample_id",
    "natural_sort_key",
    "parse_wsi_filename",
    "stain_regex",
]
