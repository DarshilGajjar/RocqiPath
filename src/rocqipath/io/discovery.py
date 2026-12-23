"""Find slides and patches on disk and pair them up.

The workflows use these helpers to turn folders into lists of files. Results
are always sorted, so the same folder gives the same order on every machine.

`WSI_EXTENSIONS` is the one list of slide formats the package looks for in
folders: Aperio ``.svs``, Hamamatsu ``.ndpi``/``.vms``/``.vmu``, Leica
``.scn``, 3DHISTECH ``.mrxs`` and (OME-)TIFF. `IMAGE_EXTENSIONS` lists ordinary
image formats used for patches. Extensions are compared in lower case. Hidden
files (name starting with a dot, such as the ``._slide.svs`` files macOS
leaves on external drives) are never treated as slides.

"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Pattern, Sequence

from rocqipath._internal.logging import logger

from rocqipath.io.naming import (
    DEFAULT_MOVING_NAME,
    DEFAULT_REFERENCE_NAME,
    natural_sort_key,
    parse_wsi_filename,
)

#: Slide file extensions looked for in folders, for every workflow.
WSI_EXTENSIONS = (".svs", ".tif", ".tiff", ".ndpi", ".scn", ".mrxs", ".vms", ".vmu")
#: Ordinary image extensions looked for in patch folders.
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".tif", ".tiff"})


def ensure_directory(path: str | Path, *, create: bool = True) -> Path:
    """Resolve a directory path and optionally create it.

    Args:
        path (str | Path):
            Directory to resolve.
        create (bool):
            Create the directory (with parents) when missing; when ``False`` a
            missing directory raises ``FileNotFoundError``.

    Returns:
        Path:
            The absolute directory path.

    """
    resolved = Path(path).resolve()
    if not resolved.is_dir():
        if create:
            resolved.mkdir(parents=True, exist_ok=True)
        else:
            raise FileNotFoundError(f"Directory not found: {resolved}")
    return resolved


def detect_wsi_format(path: str) -> str | None:
    """Return the recognized WSI extension for ``path``, or ``None``.

    Args:
        path (str):
            File path or name; only its lowercase name is checked.

    Returns:
        str | None:
            The matching extension (``.ome.tiff`` and ``.ome.tif`` are checked
            first), or ``None``.

    """
    name = Path(path).name.lower()
    if name.endswith(".ome.tiff"):
        return ".ome.tiff"
    if name.endswith(".ome.tif"):
        return ".ome.tif"
    return next((ext for ext in WSI_EXTENSIONS if name.endswith(ext)), None)


def is_wsi_file(path: str | Path) -> bool:
    """Return whether ``path`` is named like a slide.

    Only the name is checked; the file is not opened.

    Args:
        path (str | Path):
            File path or name.

    Returns:
        bool:
            ``True`` for an extension in `WSI_EXTENSIONS`, unless the name starts
            with a dot (hidden file).

    """
    return not Path(path).name.startswith(".") and detect_wsi_format(str(path)) is not None


def list_slides(sources: Sequence[str | Path]) -> list[Path]:
    """Expand a mix of slide files and folders into slide paths.

    Args:
        sources (Sequence[str | Path]):
            Slide files, taken as given whatever their extension, and folders,
            whose slides are listed without searching subfolders.

    Returns:
        list[Path]:
            Slides in the order given, folder contents sorted by name. A slide
            named twice is returned once.

    """
    slides: list[Path] = []
    for source in map(Path, sources):
        if source.is_dir():
            slides.extend(sorted(p for p in source.iterdir() if p.is_file() and is_wsi_file(p)))
        else:
            slides.append(source)
    return list(dict.fromkeys(slides))


def discover_matching_files(
    directory: str | Path,
    pattern: Pattern[str],
    *,
    group: str = "sample_id",
) -> list[tuple[str, str]]:
    """Recursively discover filenames matching ``pattern``.

    Args:
        directory (str | Path):
            Folder searched recursively; a missing folder gives an empty list.
        pattern (Pattern[str]):
            Compiled regex matched against each file name.
        group (str):
            Named group of ``pattern`` whose text is returned as the key.

    Returns:
        list[tuple[str, str]]:
            ``(group text, absolute path)`` pairs sorted naturally by key, then
            path.

    """
    root = Path(directory)
    if not root.is_dir():
        return []
    matches: list[tuple[str, str]] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        match = pattern.match(path.name)
        if match:
            matches.append((match.group(group), str(path.resolve())))
    return sorted(matches, key=lambda item: (natural_sort_key(item[0]), natural_sort_key(item[1])))


def discover_pair_folders(
    input_dir: str | Path,
    reference_name: str = DEFAULT_REFERENCE_NAME,
    moving_name: str = DEFAULT_MOVING_NAME,
) -> list[str]:
    """Return direct subfolders containing a reference or moving directory.

    Args:
        input_dir (str | Path):
            Folder whose direct subfolders are checked.
        reference_name (str):
            Name of the reference subfolder to look for.
        moving_name (str):
            Name of the moving subfolder to look for.

    Returns:
        list[str]:
            Names of subfolders holding a reference or a moving folder, sorted.

    """
    root = Path(input_dir)
    found: list[str] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        if (entry / reference_name).is_dir() or (entry / moving_name).is_dir():
            found.append(entry.name)
    return found


def index_pair_folder(
    pair_path: str | Path,
    pattern: Pattern[str],
    reference_name: str = DEFAULT_REFERENCE_NAME,
    moving_name: str = DEFAULT_MOVING_NAME,
) -> dict[tuple[str, str], str]:
    """Index reference/moving slides by sample ID while preserving first duplicates.

    Args:
        pair_path (str | Path):
            Pair folder holding the reference and moving subfolders.
        pattern (Pattern[str]):
            Compiled filename regex with ``sample_id`` and ``role`` groups. Files
            that do not match, or whose role disagrees with their folder, are logged
            and skipped.
        reference_name (str):
            Reference subfolder name.
        moving_name (str):
            Moving subfolder name.

    Returns:
        dict[tuple[str, str], str]:
            ``(sample_id, 'reference' | 'moving')`` mapped to the slide path. On
            duplicates the first file (sorted by name) is kept.

    """
    root = Path(pair_path)
    index: dict[tuple[str, str], str] = {}
    for label, role in ((reference_name, "reference"), (moving_name, "moving")):
        subdir = root / label
        if not subdir.is_dir():
            continue
        for path in sorted(subdir.iterdir()):
            if not path.is_file() or not is_wsi_file(path.name):
                continue
            parsed = parse_wsi_filename(path.name, pattern)
            if parsed is None:
                logger.warning(f"Filename did not match pattern, skipping: {path.name}")
                continue
            sample_id, parsed_role = parsed
            if parsed_role != label.lower():
                logger.warning(
                    f"Role mismatch for {path.name}: filename says {parsed_role!r}, "
                    f"but file is inside {label!r}; skipping"
                )
                continue
            key = (sample_id, role)
            if key in index:
                logger.warning(f"Duplicate key {key!r} — keeping first. Ignoring: {path}")
            else:
                index[key] = str(path)
    return index


def build_sample_pairs(
    index: dict[tuple[str, str], str],
) -> list[tuple[str, str, str]]:
    """Match indexed reference and moving slides by sample identifier.

    Args:
        index (dict[tuple[str, str], str]):
            Mapping from ``(sample_id, role)`` to path, as built by
            :func:`index_pair_folder`.

    Returns:
        list[tuple[str, str, str]]:
            ``(sample_id, reference_path, moving_path)`` for every sample with both
            slides, sorted by sample; incomplete samples are logged and left out.

    """
    sample_ids = sorted({sample_id for sample_id, _role in index})
    pairs: list[tuple[str, str, str]] = []
    for sample_id in sample_ids:
        reference_path = index.get((sample_id, "reference"))
        moving_path = index.get((sample_id, "moving"))
        if reference_path and moving_path:
            pairs.append((sample_id, reference_path, moving_path))
        else:
            if not reference_path:
                logger.error(f"{sample_id}: moving slide found but reference is missing")
            if not moving_path:
                logger.error(f"{sample_id}: reference slide found but moving is missing")
    return pairs


def find_aligned_wsi(
    aligned_dir: str | Path,
    biomarker: str,
    sample_id: str,
    reference_channel: str,
    *,
    priority_keywords: Sequence[str] | None = None,
    sort_mode: Literal["natural", "lexical"] = "natural",
    resolve: bool = True,
) -> str | None:
    """Find the aligned slide of one sample and biomarker.

    Two layouts are searched, in this order:

    1. the output of `rocqipath.align`:
       ``<aligned_dir>/<sample_id>_<biomarker>/*.ome.tif*``;
    2. one folder per biomarker:
       ``<aligned_dir>/<biomarker>/<sample_id>_<reference_channel>/*.ome.tif*``.

    Args:
        aligned_dir (str | Path):
            Alignment output folder.
        biomarker (str):
            Biomarker name, e.g. ``CD8``; folder names are tried lowercased and as
            given.
        sample_id (str):
            Sample identifier.
        reference_channel (str):
            Reference stain name, used by the per-biomarker layout.
        priority_keywords (Sequence[str] | None):
            When a folder holds several OME-TIFFs, the first keyword matching
            exactly one file picks it. Default: the biomarker, ``moving``, ``ihc``,
            ``aligned``.
        sort_mode (Literal['natural', 'lexical']):
            ``natural`` or ``lexical`` ordering of candidate files; other values
            raise ``ValueError``.
        resolve (bool):
            Return an absolute path instead of the path as found.

    Returns:
        str | None:
            Path to the chosen OME-TIFF, or ``None`` when no candidate folder holds
            one. If keywords cannot decide, the first file in sort order is
            returned and a warning is logged.

    Raises:
        ValueError:
            If ``sort_mode`` is unknown.

    """
    if sort_mode not in ("natural", "lexical"):
        raise ValueError(f"Unknown aligned-file sort mode: {sort_mode!r}")
    root = Path(aligned_dir)
    folders = (
        root / f"{sample_id}_{biomarker.lower()}",
        root / f"{sample_id}_{biomarker}",
        root / biomarker / f"{sample_id}_{reference_channel}",
        root / biomarker.lower() / f"{sample_id}_{reference_channel}",
    )
    hits: list[Path] = []
    for folder in folders:
        hits = sorted(
            (path for path in folder.glob("*.ome.tif*") if path.is_file()),
            key=natural_sort_key if sort_mode == "natural" else None,
        )
        if hits:
            break
    else:
        return None

    if priority_keywords is None:
        priority_keywords = (biomarker.lower(), "moving", "ihc", "aligned")
    if len(hits) > 1:
        for keyword in priority_keywords:
            preferred = [path for path in hits if keyword.casefold() in path.name.casefold()]
            if len(preferred) == 1:
                hits = preferred
                break
        else:
            logger.warning(f"Several aligned slides in {hits[0].parent}; using {hits[0].name}")
    return str(hits[0].resolve() if resolve else hits[0])


def discover_patch_pairs(directory: str | Path) -> list[tuple[str, str, str]]:
    """Discover paired patch images from manifests or supported filenames.

    Args:
        directory (str | Path):
            Patch folder; a missing folder gives an empty list.

    Returns:
        list[tuple[str, str, str]]:
            ``(reference, moving, id)`` triples of absolute paths. Read from
            ``*_metadata.json`` manifests first, then ``*_reference.png`` /
            ``*_moving.png`` names, then same-named files in ``HnE/`` and ``IHC/``.

    """
    root = Path(directory)
    if not root.is_dir():
        return []
    pairs: list[tuple[str, str, str]] = []
    for manifest in sorted(root.glob("*_metadata.json"), key=natural_sort_key):
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        for patch in payload.get("patches", []):
            declared = [
                value
                for key, value in patch.items()
                if key.endswith("_path") and isinstance(value, str)
            ]
            if len(declared) < 2:
                continue
            resolved = []
            for value in declared[:2]:
                path = root / value
                if not path.is_file():  # the folder was moved after extraction
                    path = root / path.name
                resolved.append(str(path.resolve()))
            if all(Path(path).is_file() for path in resolved):
                pairs.append((resolved[0], resolved[1], str(patch.get("id", ""))))
    if pairs:
        return pairs
    for reference in sorted(root.glob("*_reference.png"), key=natural_sort_key):
        moving = reference.with_name(reference.name.removesuffix("_reference.png") + "_moving.png")
        if moving.is_file():
            pairs.append((str(reference.resolve()), str(moving.resolve()), reference.name))
    if pairs:
        return pairs
    reference_dir, target_dir = root / "HnE", root / "IHC"
    if reference_dir.is_dir() and target_dir.is_dir():
        for reference in sorted(reference_dir.glob("*.png"), key=natural_sort_key):
            target = target_dir / reference.name
            if target.is_file():
                pairs.append((str(reference.resolve()), str(target.resolve()), reference.name))
    return pairs


def discover_files(root: str | Path, stains: list[str]) -> list[Path]:
    """Recursively find images inside folders named after the wanted stains.

    Only the name of ``root`` and the folders below it are compared, so where
    the dataset itself is stored never matters.

    Args:
        root (str | Path):
            Folder searched recursively.
        stains (list[str]):
            Folder names to keep, in any letter case; empty or containing
            ``all`` keeps every image.

    Returns:
        list[Path]:
            Sorted image paths.

    """
    root = Path(root)
    images = sorted(p for p in root.rglob("*") if p.suffix.lower() in IMAGE_EXTENSIONS)
    wanted = {stain.lower() for stain in stains}
    if not wanted or "all" in wanted:
        return images
    return [
        path
        for path in images
        if wanted & {part.lower() for part in (root.absolute().name, *path.relative_to(root).parts)}
    ]


__all__ = [
    "IMAGE_EXTENSIONS",
    "WSI_EXTENSIONS",
    "build_sample_pairs",
    "detect_wsi_format",
    "discover_files",
    "discover_matching_files",
    "discover_pair_folders",
    "discover_patch_pairs",
    "ensure_directory",
    "find_aligned_wsi",
    "index_pair_folder",
    "is_wsi_file",
    "list_slides",
]
