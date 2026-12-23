"""Write and read the JSON files that describe what a workflow produced.

Three kinds of manifest exist:

* the *region manifest* beside every extracted region or core
  (``region_001_manifest.json``): where on the slide it came from, its
  magnification and its pixel size. `rocqipath.io.slide` reads it back when the
  image is opened by a later workflow, and extraction compares it with the
  current settings to decide whether an existing file can be kept;
* the *slide manifest* (``<slide>_manifest.json``): the list of regions of one
  slide;
* the *run manifest* ``rocqipath.json`` in the output folder: settings,
  inputs, summary and items of the latest run of each workflow. It is what
  makes an output folder usable as the input of the next workflow.

Boxes are stored twice: as fractions of the slide size and in level-0 pixels.

"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict


def region_is_current(region_dir: Path, tag: str, expected: dict[str, Any]) -> bool:
    """Return whether an existing region is exactly what would be written now.

    Files alone are not enough: after a change of slide, magnification or
    detection settings, ``region_001.tif`` may show something else.

    Args:
        region_dir (Path):
            Folder of the region.
        tag (str):
            Region file stem, for example ``region_001``.
        expected (dict[str, Any]):
            Manifest entries the region must have.

    Returns:
        bool:
            ``True`` when the TIFF and preview exist and the manifest holds
            every expected entry with the same value.

    """
    try:
        stored = json.loads((region_dir / f"{tag}_manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        (region_dir / f"{tag}.tif").is_file()
        and (region_dir / f"{tag}_preview.jpg").is_file()
        and isinstance(stored, dict)
        and all(stored.get(k) == v for k, v in json.loads(json.dumps(expected)).items())
    )


def write_region_manifest(
    manifest_path: Path,
    *,
    pipeline: str,
    sample_id: str,
    region_number: int,
    source_file: str,
    rel_box: dict[str, float],
    abs_box: dict[str, int],
    full_slide_dims: dict[str, int],
    detection_source: str,
    extra_meta: dict[str, Any] | None = None,
) -> None:
    """Write the manifest of one extracted region.

    Args:
        manifest_path (Path):
            JSON file to write (overwritten).
        pipeline (str):
            Name of the producing pipeline.
        sample_id (str):
            Sample identifier.
        region_number (int):
            Index of the region within the slide.
        source_file (str):
            Slide the region came from.
        rel_box (dict[str, float]):
            Box as fractions of the slide size.
        abs_box (dict[str, int]):
            Box in level-0 pixels.
        full_slide_dims (dict[str, int]):
            Slide size in level-0 pixels.
        detection_source (str):
            How the region was found, e.g. a threshold or a model.
        extra_meta (dict[str, Any] | None):
            Extra keys merged into the top level; they override the standard keys.

    """
    generated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    manifest: dict[str, Any] = {
        "generated_at": generated_at,
        "pipeline": pipeline,
        "sample_id": sample_id,
        "region_number": region_number,
        "source_file": source_file,
        "detection_source": detection_source,
        "coordinates": {"relative": rel_box, "absolute_pixels": abs_box},
        "full_slide_dims": full_slide_dims,
    }
    if extra_meta:
        manifest.update(extra_meta)
    with open(manifest_path, "w") as stream:
        json.dump(manifest, stream, indent=2)


def write_slide_manifest(
    path: Path,
    *,
    pipeline: str,
    sample_id: str,
    source_file: str,
    n_regions: int,
    regions: list[dict[str, Any]],
    extra_meta: dict[str, Any] | None = None,
) -> None:
    """Write a slide-level summary for every extracted region.

    Args:
        path (Path):
            JSON file to write (overwritten).
        pipeline (str):
            Name of the producing pipeline.
        sample_id (str):
            Sample identifier.
        source_file (str):
            Slide the regions came from.
        n_regions (int):
            Number of regions extracted.
        regions (list[dict[str, Any]]):
            One summary dict per region.
        extra_meta (dict[str, Any] | None):
            Extra keys merged into the top level; they override the standard keys.

    """
    generated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    manifest = {
        "generated_at": generated_at,
        "pipeline": pipeline,
        "sample_id": sample_id,
        "source_file": source_file,
        "n_regions": n_regions,
        "regions": regions,
    }
    if extra_meta:
        manifest.update(extra_meta)
    with open(path, "w") as stream:
        json.dump(manifest, stream, indent=2)


def load_manifest(manifest_path: str) -> dict[str, Any]:
    """Load and validate a WSI-comparison case manifest.

    Args:
        manifest_path (str):
            Case manifest JSON. Must hold ``case_id``, ``model``, ``split``,
            ``wsi_dir`` and ``stains`` with ``gt_he``, ``gt_ihc`` and
            ``prediction_ihc``.

    Returns:
        dict[str, Any]:
            The parsed manifest.

    Raises:
        FileNotFoundError:
            If the file does not exist.
        ValueError:
            If required keys or stains are missing.

    """
    if not Path(manifest_path).is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")
    with open(manifest_path, encoding="utf-8") as stream:
        manifest = json.load(stream)
    required_keys = {"case_id", "model", "split", "wsi_dir", "stains"}
    missing = required_keys - manifest.keys()
    if missing:
        raise ValueError(f"Manifest is missing required keys: {missing}")
    required_stains = {"gt_he", "gt_ihc", "prediction_ihc"}
    missing_stains = required_stains - manifest["stains"].keys()
    if missing_stains:
        raise ValueError(
            f"Manifest stains block is incomplete. Missing: {missing_stains}"
        )
    return manifest


#: File name of the run manifest every workflow writes into its output folder.
RUN_MANIFEST = "rocqipath.json"
#: Version of the run-manifest layout; bump when it changes incompatibly.
RUN_MANIFEST_SCHEMA = 1


def _json_safe(value: Any) -> Any:
    """Convert values json cannot encode (paths, classes, numpy scalars)."""
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "item") and callable(value.item):
        try:
            return value.item()
        except (TypeError, ValueError):
            pass
    return repr(value) if isinstance(value, type) else str(value)


def _relative(path: Path, root: Path) -> str:
    """Store paths inside ``root`` relative to it so folders can be moved."""
    try:
        return Path(path).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(Path(path).resolve())


def write_run_manifest(result: Any, inputs: Any = ()) -> Path:
    """Record a workflow run in ``<output_dir>/rocqipath.json``.

    One folder may hold the output of several workflows (for example
    training and applying a stain normalizer); each workflow's latest run is
    kept under its name.

    Args:
        result (rocqipath.Result):
            The finished run.
        inputs (iterable of path):
            The inputs it consumed, recorded for provenance.

    Returns:
        pathlib.Path:
            The manifest file.

    """
    from rocqipath import __version__

    root = Path(result.output_dir)
    path = root / RUN_MANIFEST
    runs: Dict[str, Any] = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if existing.get("schema") == RUN_MANIFEST_SCHEMA:
                runs = dict(existing.get("runs", {}))
        except ValueError:
            runs = {}
    runs[result.workflow] = {
        "rocqipath_version": __version__,
        "created": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "config": result.config.to_dict() if result.config is not None else None,
        "inputs": [str(Path(p).resolve()) for p in inputs],
        "summary": result.summary,
        "items": [
            {
                "sample_id": item.sample_id,
                "role": item.role,
                "path": _relative(item.path, root),
                "magnification": item.magnification,
                "source": str(item.source) if item.source is not None else None,
                "meta": item.meta,
            }
            for item in result.items
        ],
    }
    manifest = {"schema": RUN_MANIFEST_SCHEMA, "runs": runs}
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(manifest, indent=2, default=_json_safe), encoding="utf-8")
    temporary.replace(path)
    return path


def read_run_manifest(folder: str | Path) -> list:
    """Read the results recorded in ``<folder>/rocqipath.json``.

    Args:
        folder (str or pathlib.Path):
            A workflow output folder.

    Returns:
        list of rocqipath.Result:
            One result per workflow run recorded there. Item paths are absolute
            again; ``config`` is rebuilt when the workflow is registered.

    Raises:
        FileNotFoundError:
            If the folder has no run manifest.
        ValueError:
            If the manifest uses an unknown schema version.

    """
    import rocqipath.api  # noqa: F401  (fills WORKFLOWS, needed to rebuild `config`)
    from rocqipath.registry import WORKFLOWS, Item, Result

    root = Path(folder).resolve()
    path = root / RUN_MANIFEST
    if not path.is_file():
        raise FileNotFoundError(f"No {RUN_MANIFEST} in {root}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema") != RUN_MANIFEST_SCHEMA:
        raise ValueError(
            f"{path} uses manifest schema {manifest.get('schema')!r}; "
            f"this RocqiPath reads schema {RUN_MANIFEST_SCHEMA}"
        )
    results = []
    for name, run in manifest.get("runs", {}).items():
        config = None
        if name in WORKFLOWS and run.get("config") is not None:
            try:
                config = WORKFLOWS[name].config.from_dict(run["config"])
            except (TypeError, ValueError):
                config = None
        items = tuple(
            Item(
                sample_id=entry["sample_id"],
                role=entry["role"],
                path=(root / entry["path"]).resolve(),
                magnification=entry.get("magnification"),
                source=Path(entry["source"]) if entry.get("source") else None,
                meta=entry.get("meta") or {},
            )
            for entry in run.get("items", [])
        )
        results.append(
            Result(
                workflow=name,
                output_dir=root,
                items=items,
                summary=run.get("summary") or {},
                config=config,
                manifest_path=path,
            )
        )
    return results


__all__ = [
    "RUN_MANIFEST",
    "RUN_MANIFEST_SCHEMA",
    "load_manifest",
    "read_run_manifest",
    "region_is_current",
    "write_region_manifest",
    "write_run_manifest",
    "write_slide_manifest",
]
