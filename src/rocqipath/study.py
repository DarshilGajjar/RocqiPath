"""One fixed folder layout for a paired H&E and IHC study, and a check of it.

``rocqipath init`` makes the folders and ``rocqipath check`` reports what would go
wrong in them, before any slow step runs::

    CD8study/
        slides/
            CD8/                  one folder per marker
                he/    case01_he.svs
                ihc/   case01_ihc.svs
                pred/  case01_ihc.tiff or case01_pred.tiff (optional)
        results/

``slides/`` is the input folder `rocqipath.align` expects with
``reference_name="he"`` and ``moving_name="ihc"``. The check uses the same file
name rules as `rocqipath.align`, which skips files that break them.

Only file names and slide metadata are read, no pixels: a slide whose image data
is damaged can still pass.

"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Sequence, Union

from rocqipath.io.discovery import IMAGE_EXTENSIONS, is_wsi_file
from rocqipath.io.naming import build_filename_pattern, natural_sort_key, parse_wsi_filename
from rocqipath.io.output import safe_name

#: Subfolder of a marker mapped to the endings its file names may have.
_ENDINGS = {"he": ("he",), "ihc": ("ihc",), "pred": ("ihc", "pred")}
#: Workflows a paired study uses. Without ``align`` nothing else can start.
_STEPS = ("align", "extract_patches", "quantify_ihc", "compare")


@dataclass
class StudyReport:
    """What `check_study` found.

    Args:
        slides (List[str]):
            One line per readable slide: file, magnification and pixel size.
        tools (List[str]):
            One line per workflow: name and whether it can run here.
        problems (List[str]):
            Things that make a step fail or leave a slide out.
        warnings (List[str]):
            Things that need a setting or make a result less certain.
        pairs (int):
            Samples with both an H&E and an IHC slide, summed over the markers.
        align_backend (str):
            Backend that can align here: ``"valis"``, ``"tia"`` or empty.

    """

    slides: List[str] = field(default_factory=list)
    tools: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    pairs: int = 0
    align_backend: str = ""


def init_study(study: Union[str, Path], markers: Sequence[str]) -> List[Path]:
    """Create the folders of a study; existing folders and files are kept.

    Args:
        study (str | Path):
            Study folder, created when missing.
        markers (Sequence[str]):
            IHC markers, each of which gets a folder, for example ``["CD8"]``.

    Returns:
        List[Path]:
            The folders slides go into.

    Raises:
        ValueError:
            If a marker cannot be used as a folder name.

    """
    for marker in markers:
        if safe_name(marker) != marker:
            raise ValueError(f"{marker!r} cannot be a folder name; use letters, digits, '-' and '_'")
    root = Path(study)
    folders = [root / "slides" / marker / kind for marker in markers for kind in _ENDINGS]
    for folder in [*folders, root / "results"]:
        folder.mkdir(parents=True, exist_ok=True)
    return folders


def check_study(study: Union[str, Path]) -> StudyReport:
    """Check the layout, names, pairs, slide metadata and installed tools of a study.

    Args:
        study (str | Path):
            Folder made by `init_study`.

    Returns:
        StudyReport:
            The findings; the study is ready when ``problems`` is empty.

    """
    root, report = Path(study), StudyReport()
    _check_tools(report)
    slides = root / "slides"
    if not slides.is_dir():
        report.problems.append(f"{slides} does not exist. Create the folders with: rocqipath init")
        return report
    markers = []
    for entry in _entries(slides):
        name = entry.relative_to(root).as_posix()
        if entry.is_file() and is_wsi_file(entry):
            report.problems.append(f"{name}: slides belong in slides/<marker>/he or slides/<marker>/ihc")
        elif entry.is_dir() and entry.name.lower() in _ENDINGS and not any((entry / kind).is_dir() for kind in ("he", "ihc")):
            report.problems.append(f"{name}: the marker folder is missing; move it to slides/<marker>/{entry.name}")
        elif entry.is_dir():
            markers.append(entry)
    if not markers and not report.problems:
        report.problems.append("slides/ has no marker folder. Create one with: rocqipath init")
    for marker in markers:
        _check_marker(root, marker, report)
    return report


def _entries(folder: Path) -> List[Path]:
    """List a folder in natural order without hidden files."""
    visible = (path for path in folder.iterdir() if not path.name.startswith("."))
    return sorted(visible, key=lambda path: natural_sort_key(path.name))


def _check_marker(root: Path, marker: Path, report: StudyReport) -> None:
    """Check the names, pairs and metadata of one marker's slides."""
    samples: Dict[str, Dict[str, Path]] = {}
    for kind in _ENDINGS:
        folder = marker / kind
        if folder.is_dir():
            samples[kind] = _check_names(root, folder, report)
            continue
        samples[kind] = {}
        if kind != "pred":
            report.problems.append(f"{folder.relative_to(root).as_posix()}: folder is missing")
    name = marker.relative_to(root).as_posix()
    he, ihc, pred = samples["he"], samples["ihc"], samples["pred"]
    if not (he or ihc):
        report.problems.append(f"{name}: no slides yet with a usable name")
    for sample in sorted(he.keys() ^ ihc.keys(), key=natural_sort_key):
        missing, kind = ("IHC", "ihc") if sample in he else ("H&E", "he")
        report.problems.append(f"{name}: {sample}: no {missing} slide; expected {kind}/{sample}_{kind}.<ext>")
    paired = he.keys() & ihc.keys()
    report.pairs += len(paired)
    for sample in sorted(pred.keys() - paired, key=natural_sort_key):
        report.warnings.append(f"{name}: {sample}: the prediction has no H&E and IHC pair to compare with")

    from rocqipath.utils.extras import module_available

    if not module_available("openslide"):
        message = "OpenSlide does not load here, so no slide was opened. Install openslide-python and openslide-bin"
        if message not in report.problems:
            report.problems.append(message)
        return
    for paths in samples.values():
        for path in paths.values():
            _check_metadata(path, path.relative_to(root).as_posix(), report)


def _check_names(root: Path, folder: Path, report: StudyReport) -> Dict[str, Path]:
    """Return the slides of one folder by sample ID and report the files that would be skipped."""
    kind = folder.name
    endings = _ENDINGS[kind]
    pattern = re.compile(build_filename_pattern("ihc", "pred" if kind == "pred" else "he"), re.IGNORECASE)
    wanted = " or ".join(f"<sample>_{ending}" for ending in endings)
    found: Dict[str, Path] = {}
    for path in _entries(folder):
        name = path.relative_to(root).as_posix()
        if path.is_symlink() and not path.exists():
            report.problems.append(f"{name}: broken link to {path.readlink()}")
        elif path.is_dir():
            if any(is_wsi_file(inner) for inner in path.iterdir()):
                report.problems.append(f"{name}: slides in subfolders are not read; move them up into {kind}/")
        elif is_wsi_file(path):
            parsed = parse_wsi_filename(path.name, pattern)
            if parsed is None or parsed[1] not in endings:
                extension = "".join(path.suffixes[-2:]) if ".ome." in path.name.lower() else path.suffix
                report.problems.append(f"{name}: would be skipped; files in {kind}/ must be named {wanted}{extension}")
            elif parsed[0] in found:
                report.problems.append(f"{name}: more than one {kind} slide of {parsed[0]}; keep one")
            else:
                found[parsed[0]] = path
        elif path.suffix.lower() in IMAGE_EXTENSIONS:
            report.problems.append(f"{name}: {path.suffix} files are not read as slides; use the scanner file or a TIFF")
    return found


def _check_metadata(path: Path, name: str, report: StudyReport) -> None:
    """Report the magnification and pixel size of one slide, or why they are not known."""
    import openslide

    from rocqipath.io.slide import slide_calibration

    try:
        plain = openslide.OpenSlide.detect_format(str(path)) is None
        scale = slide_calibration(path)
    except ValueError:  # the one error slide_calibration raises for a slide it could open
        report.slides.append(f"{name}  magnification unknown")
        report.warnings.append(
            f"{name}: records no magnification. Steps that need it stop until you pass the scan "
            "objective, for example --source-magnification 40 for quantify-ihc"
        )
    except Exception as exc:
        reason = (str(exc).strip() or type(exc).__name__).splitlines()[0]
        report.problems.append(f"{name}: cannot be opened ({reason})")
        return
    else:
        recorded = scale.mpp_source == "metadata"
        report.slides.append(
            f"{name}  {scale.magnification:g}x  {scale.mpp_x:.4f} um/px {'recorded' if recorded else 'ESTIMATED'}"
        )
        if not recorded:
            report.warnings.append(
                f"{name}: no pixel size that fits {scale.magnification:g}x is recorded, so cell areas "
                "and densities will be estimates"
            )
    if plain:
        report.warnings.append(
            f"{name}: OpenSlide cannot read this file, so some steps load all of it into memory; "
            "a scanner file or a tiled TIFF avoids that"
        )


def _check_tools(report: StudyReport) -> None:
    """Report which steps of a paired study can run in this environment."""
    from rocqipath.registry import get_workflow
    from rocqipath.utils.extras import missing_extras, readiness, ready_backends

    for step in _STEPS:
        workflow = get_workflow(step)
        status = readiness(workflow)
        report.tools.append(f"{workflow.cli_name:<16} {status}")
        default_ready = not missing_extras(workflow, {})
        if step == "align" and default_ready:
            report.align_backend = "valis"
        elif step == "align" and ready_backends(workflow):
            report.align_backend = "tia"
        elif step == "align":
            report.problems.append(
                "align cannot run in this environment: install rocqipath[valis], "
                "or rocqipath[tia] in a separate environment"
            )
        elif not default_ready and not ready_backends(workflow):
            report.warnings.append(f"{workflow.cli_name} cannot run in this environment: {status}")


__all__ = ["StudyReport", "check_study", "init_study"]
