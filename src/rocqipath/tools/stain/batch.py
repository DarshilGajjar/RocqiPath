"""Train and apply stain normalizers on folders of patches.

`run_stain_normalization_train` fits one normalizer:

1. Find the reference images (`rocqipath.io.discovery.discover_files` for
   folders; listed files are used as they are).
2. Read each one and keep it when enough of it is tissue
   (``fit_min_tissue``, measured after brightness standardization so that grey
   glass does not count). Kept patches are resized to 256 x 256 pixels.
3. Reinhard adds up color statistics over every kept patch. Macenko and
   Vahadane take a random sample (fixed seed) of at most
   ``max_train_patches`` patches and fit them stacked into one image.
4. Write ``<output_dir>/stain_normalization/<method>_weights.npz``.

`run_stain_normalization_apply` recolors images with saved weights and writes
each one to ``<output_dir>/stain_normalization/<name>/<file name>`` in the
input's own format and pixel size. It also appends to
``stain_normalization/normalized.jsonl`` which source file and which weights
every output was made from; ``resume`` uses that record.

Images are read as 8-bit RGB. TIFF tags such as the resolution are not copied.

"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from itertools import chain, islice
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Tuple

import cv2 as cv
import numpy as np

from rocqipath._internal.console import (
    print_banner,
    print_counts,
    print_done,
    print_error,
    print_info,
    print_section,
    print_step,
    print_summary_table,
    print_warn,
    track,
)
from rocqipath.io.discovery import discover_files
from rocqipath.io.images import imread_rgb, imwrite_rgb
from rocqipath.io.output import OutputLayout
from rocqipath.tools.stain.config import StainConfig
from rocqipath.tools.stain.normalizers import (
    ReinhardNormalizer,
    get_normalizer,
    od_tissue_fraction,
    standardize_brightness,
)
from rocqipath.utils.exceptions import ExtractionError


def _collect_images(inputs, stains, output_dir) -> List[Tuple[Path, Path]]:
    """Pair each input image with the folder its output name is relative to.

    Args:
        inputs (path or list of paths):
            Folders are searched recursively and filtered by ``stains``; listed
            files are always used.
        stains (list of str):
            Folder names to keep, or ``["all"]``.
        output_dir (path):
            Output root. Normalized images below it are not taken as input when
            it lies inside a searched folder.

    Returns:
        List[Tuple[Path, Path]]:
            ``(image, base folder)`` pairs.

    Raises:
        ExtractionError:
            If there is no image at all.

    """
    sources = [inputs] if isinstance(inputs, (str, Path)) else list(inputs)
    collected: List[Tuple[Path, Path]] = []
    produced = OutputLayout(output_dir).module_dir("stain_normalization", create=False)
    for source in map(Path, sources):
        if source.is_dir():
            collected.extend(
                (path, source)
                for path in discover_files(source, stains)
                if produced not in path.resolve().parents
            )
        else:
            collected.append((source, source.parent))
    if not collected:
        raise ExtractionError(
            f"No images found for stains {list(stains)}. Folders are searched for subfolders "
            f'with these names; use stains=["all"] to take every image.'
        )
    return collected


def output_paths(inputs, stains, output_dir) -> List[Tuple[Path, Path]]:
    """Pair each input image with the file its normalized copy is written to.

    The output folder is named after the image's path relative to the folder
    it was found in. Images that would share a name (the same file name
    passed from different folders) are prefixed with their parent folder.

    Args:
        inputs (path or list of paths):
            Image files or folders.
        stains (list of str):
            Folder names to keep, as in `rocqipath.io.discovery.discover_files`.
        output_dir (path):
            Output root.

    Returns:
        List[Tuple[Path, Path]]:
            ``(input image, output file)`` pairs; folders are not created.

    Raises:
        ExtractionError:
            If there is no input image.
        ValueError:
            If two inputs still map to the same output file.

    """
    collected = _collect_images(inputs, stains, output_dir)
    names = ["__".join(path.relative_to(root).with_suffix("").parts) for path, root in collected]
    counts = Counter(names)
    names = [
        f"{path.parent.name}__{name}" if counts[name] > 1 else name
        for (path, _root), name in zip(collected, names)
    ]
    repeated = sorted(name for name, count in Counter(names).items() if count > 1)
    if repeated:
        raise ValueError(f"Several inputs would be written to the same output: {', '.join(repeated)}")
    layout = OutputLayout(output_dir)
    return [
        (path, layout.item_dir("stain_normalization", name, create=False) / path.name)
        for (path, _root), name in zip(collected, names)
    ]


def _tissue_patches(files: Iterable[Path], min_tissue: float) -> Iterator[np.ndarray]:
    """Yield the reference images that hold enough tissue, resized to 256 px.

    Args:
        files (iterable of Path):
            Image files, read one at a time as the caller asks for them.
        min_tissue (float):
            Smallest accepted tissue fraction, 0 to 1.

    Yields:
        np.ndarray:
            ``(256, 256, 3)`` RGB ``uint8`` patch.

    """
    for path in files:
        image = imread_rgb(path)
        if image is None:
            print_error(f"Skipped unreadable image: {path}")
        elif od_tissue_fraction(standardize_brightness(image)) >= min_tissue:
            yield cv.resize(image, (256, 256))


def run_stain_normalization_train(inputs: Any, output_dir: str, cfg: StainConfig) -> Path:
    """Fit a normalizer to the tissue patches among ``inputs`` and save its weights.

    Args:
        inputs (path or list of paths):
            Reference images or folders of them.
        output_dir (str):
            Output root; the weights go to
            ``<output_dir>/stain_normalization/<cfg.method>_weights.npz`` and
            replace an existing file.
        cfg (StainConfig):
            Method and patch selection.

    Returns:
        pathlib.Path:
            The weights file.

    Raises:
        ExtractionError:
            If no image is found, or none holds enough tissue.

    """
    files = [path for path, _root in _collect_images(inputs, cfg.stains, output_dir)]
    normalizer = get_normalizer(cfg.method)
    weights = OutputLayout(output_dir).module_dir("stain_normalization") / f"{cfg.method}_weights.npz"
    is_reinhard = isinstance(normalizer, ReinhardNormalizer)

    print_banner()
    print_section("Training")
    print_summary_table(
        [
            ("Algorithm", cfg.method.upper()),
            ("Stains", ", ".join(cfg.stains)),
            ("Total files", len(files)),
            ("Patches used", "all" if is_reinhard else f"at most {cfg.max_train_patches}"),
            ("Min tissue", f"{cfg.fit_min_tissue:.0%}"),
            ("Weights out", str(weights)),
        ],
        title="Train Config",
    )

    print_step("FIT", f"Fitting {cfg.method.upper()} normaliser …")
    if not is_reinhard:
        files = [files[i] for i in np.random.default_rng(seed=42).permutation(len(files))]
    patches = _tissue_patches(track(files, "Scanning patches"), cfg.fit_min_tissue)
    first = next(patches, None)
    if first is None:
        raise ExtractionError(
            f"None of the {len(files)} image(s) holds at least {cfg.fit_min_tissue:.0%} tissue "
            f"(fit_min_tissue)."
        )
    if is_reinhard:
        normalizer.fit_from_patches(chain([first], patches))
    else:
        picked = [first, *islice(patches, cfg.max_train_patches - 1)]
        print_info(f"Fitting on {len(picked)} tissue patches.")
        normalizer.fit(np.vstack(picked))

    normalizer.save_weights(weights)
    print_done(f"Weights saved → {weights}")
    return weights


def _read_record(path: Path) -> Dict[str, list]:
    """Read which source and weights each earlier output was made from.

    Args:
        path (Path):
            The ``normalized.jsonl`` file; it may be missing.

    Returns:
        Dict[str, list]:
            Output path relative to the module folder, mapped to its origin. A
            line cut short by an interruption is ignored.

    """
    record = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                output, origin = json.loads(line)
            except ValueError:
                continue
            record[output] = origin
    return record


def run_stain_normalization_apply(
    inputs: Any, output_dir: str, cfg: StainConfig, weights: Path
) -> Dict[str, Any]:
    """Recolor images with saved weights.

    An image that cannot be read, or is too pale or empty, is reported and counted
    as failed; the others are still written. If an earlier run already wrote an
    output for it, that file stays on disk and is named in a warning; use a new
    ``output_dir`` to get only results of this run. With ``cfg.resume`` an
    output is kept only when the record shows that it was made from the same,
    unchanged source file with the same weights.

    Args:
        inputs (path or list of paths):
            Images or folders of them.
        output_dir (str):
            Output root; see `output_paths` for the file names.
        cfg (StainConfig):
            ``method`` must be the one the weights were fitted with.
        weights (pathlib.Path):
            Weights file.

    Returns:
        dict:
            Counts ``processed``, ``skipped``, ``failed`` and ``total``, and
            ``failed_files``, the list of source paths that failed.

    Raises:
        ExtractionError:
            If no image is found, the weights are missing or belong to another
            method, or every image fails.

    """
    outputs = output_paths(inputs, cfg.stains, output_dir)
    normalizer = get_normalizer(cfg.method).load_weights(weights)
    out_root = OutputLayout(output_dir).module_dir("stain_normalization")
    record_path = out_root / "normalized.jsonl"
    record = _read_record(record_path)
    weights_id = hashlib.sha256(Path(weights).read_bytes()).hexdigest()[:16]

    print_banner()
    print_section("Applying Normalisation")
    print_summary_table(
        [
            ("Algorithm", cfg.method.upper()),
            ("Weights", str(weights)),
            ("Output dir", str(out_root)),
            ("Patches", len(outputs)),
            ("Resume", "yes" if cfg.resume else "no"),
        ],
        title="Apply Config",
    )

    processed = skipped = replaced = 0
    failed: List[str] = []
    with record_path.open("a", encoding="utf-8") as record_file:
        for source, out_path in track(outputs, "Normalising"):
            key = out_path.relative_to(out_root).as_posix()
            try:
                origin = [str(source.resolve()), source.stat().st_mtime_ns, weights_id]
                earlier = record.get(key)
                if cfg.resume and out_path.exists() and earlier == origin:
                    skipped += 1
                    continue
                image = imread_rgb(source)
                if image is None:
                    raise ValueError("not a readable image")
                imwrite_rgb(out_path, normalizer.transform(image))
            except Exception as exc:
                failed.append(str(source))
                print_error(f"Failed [{source.name}]: {exc}")
                if out_path.exists():
                    print_error(f"{out_path} is left from an earlier run; do not use it.")
                continue
            processed += 1
            replaced += earlier is not None and earlier[0] != origin[0]
            print(json.dumps([key, origin]), file=record_file, flush=True)

    if replaced:
        print_warn(
            f"{replaced} output(s) of other source files with the same names were replaced; "
            "use a separate output_dir for each input folder to keep both."
        )
    print_counts(ok=processed, fail=len(failed), label="Normalisation")
    if len(failed) == len(outputs):
        raise ExtractionError(f"Stain normalization failed for all {len(failed)} image(s)")
    print_done(f"Normalisation complete → {out_root}")
    return {
        "processed": processed,
        "skipped": skipped,
        "failed": len(failed),
        "total": len(outputs),
        "failed_files": failed,
    }
