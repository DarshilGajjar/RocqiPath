"""The ``rocqipath`` command line, generated from the workflow registry.

Every registered workflow becomes a subcommand taking the same inputs and
output folder as its Python function, plus one flag per config field::

    rocqipath <workflow> INPUT [INPUT ...] OUTPUT [--field VALUE ...]

Flag help comes from each config's docstring. Settings most users never
change are listed only by ``--help-all``; nested backend settings use a dot,
e.g. ``--valis.max-acceptable-error-um 100``. ``--config settings.toml``
loads a saved config, which explicit flags then override.

Utility commands:

* ``rocqipath list`` shows every workflow, whether a default run can start in
  this environment, and which other backends are ready;
* ``rocqipath info SLIDE`` shows dimensions, pyramid levels, objective
  magnification and pixel size;
* ``rocqipath init STUDY MARKER`` makes the folders of a paired H&E and IHC study;
* ``rocqipath check STUDY`` reports files that would be skipped, missing pairs,
  unknown magnification and missing tools before anything slow runs.

Exit codes: 0 when everything succeeded; 1 when the run failed or some of its
inputs failed (their names are printed to stderr, results of the others are
kept), or when ``check`` found problems; 2 for a wrong command line. Errors are one-line messages. Warnings
are hidden; ``--debug`` shows them, and the traceback of a workflow error.

"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from rocqipath._internal.base_config import (
    NESTED_SEPARATOR,
    docstring_parameters,
    field_schema,
    summary_line,
)

if TYPE_CHECKING:
    from rocqipath.registry import Workflow

_SCALARS = {"int": int, "float": float, "str": str}


def _flag(name: str, prefix: str = "") -> str:
    """Return the command-line spelling of a field: ``patch_size`` -> ``--patch-size``."""
    return "--" + prefix + name.replace("_", "-")


def _plain(text: str) -> str:
    """Drop reStructuredText markup for terminal help."""
    for markup in ("``", ":func:", ":class:", ":meth:"):
        text = text.replace(markup, "")
    return text.replace("`", "")


def _help(entry: Dict[str, Any], show_all: bool) -> str:
    """Return a field's help text with its default, hidden when advanced unless ``show_all``."""
    if entry["advanced"] and not show_all:
        return argparse.SUPPRESS
    text = _plain(entry["help"] or "")
    if entry["default"] not in (None, "", [], {}):
        text += f" (default: {entry['default']})"
    return text.replace("%", "%%")


def _add_field(
    group: argparse._ArgumentGroup, entry: Dict[str, Any], show_all: bool, prefix: str = ""
) -> None:
    """Add one config field as a command-line flag."""
    dest = prefix.replace(".", NESTED_SEPARATOR) + entry["name"]
    flag = _flag(entry["name"], prefix)
    help_text = _help(entry, show_all)
    kind = entry["type"]
    if kind == "config":
        for sub in entry["fields"]:
            _add_field(group, {**sub, "advanced": True}, show_all, prefix=f"{prefix}{entry['name']}.")
        return
    common = {"dest": dest, "help": help_text, "default": argparse.SUPPRESS}
    if kind == "bool":
        group.add_argument(flag, action=argparse.BooleanOptionalAction, **common)
    elif kind == "choice":
        group.add_argument(flag, choices=entry["choices"], metavar="{" + ",".join(map(str, entry["choices"])) + "}", **common)
    elif kind in _SCALARS:
        group.add_argument(flag, type=_SCALARS[kind], metavar=kind.upper(), **common)
    elif kind == "list" and entry.get("items") in _SCALARS:
        nargs = entry.get("length") or "+"
        group.add_argument(
            flag, type=_SCALARS[entry["items"]], nargs=nargs, metavar=entry["items"].upper(), **common
        )
    else:  # mappings, lists of configs, arbitrary objects
        group.add_argument(flag, type=json.loads, metavar="JSON", **common)


def _add_workflow(subparsers: Any, workflow: Workflow, show_all: bool) -> None:
    """Add one workflow's subcommand: inputs, output folder, options and config flags."""
    parser = subparsers.add_parser(
        workflow.cli_name,
        help=workflow.summary,
        description=workflow.summary + f"\n\nNeeds: pip install rocqipath[{workflow.extra}]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("inputs", nargs="+", metavar="INPUT", help=f"Input: {workflow.inputs.kind}.")
    parser.add_argument("output_dir", metavar="OUTPUT", help="Folder for results.")
    parser.add_argument(
        "--config", dest="_config_file", type=Path, metavar="FILE", help="Load settings from a TOML file."
    )
    parser.add_argument("--help-all", action="store_true", dest="_help_all", help="Show every setting.")
    parser.add_argument("--debug", action="store_true", dest="_debug", help="Show warnings and full tracebacks.")
    if workflow.options:
        options = parser.add_argument_group("inputs")
        documented = docstring_parameters(workflow.function)
        for option in workflow.options:
            options.add_argument(
                _flag(option),
                dest=option,
                default=argparse.SUPPRESS,
                metavar="PATH",
                help=_plain(summary_line(documented.get(option, ""))),
            )
    settings = parser.add_argument_group(f"settings ({workflow.config.__name__})")
    for entry in field_schema(workflow.config):
        _add_field(settings, entry, show_all)
    parser.set_defaults(_workflow=workflow.name)


def build_parser(show_all: bool = False) -> argparse.ArgumentParser:
    """Build the root parser with one subcommand per registered workflow.

    Args:
        show_all (bool):
            Also expose advanced config fields as options on each workflow
            subcommand.

    Returns:
        argparse.ArgumentParser:
            Parser with ``list``, ``info``, ``init``, ``check`` and one
            subcommand per registered workflow.

    """
    from rocqipath.registry import list_workflows

    parser = argparse.ArgumentParser(
        prog="rocqipath",
        description="Whole-slide image processing for computational pathology.",
    )
    parser.add_argument("--version", action="store_true", help="Print the version and exit.")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    listing = subparsers.add_parser("list", help="List workflows and whether their extras are installed.")
    listing.set_defaults(_utility="list")
    info = subparsers.add_parser("info", help="Show a slide's dimensions, levels and magnification.")
    info.add_argument("slide")
    info.set_defaults(_utility="info")
    init = subparsers.add_parser("init", help="Make the folders of a paired H&E and IHC study.")
    init.add_argument("study", metavar="STUDY", help="Study folder; existing files in it are kept.")
    init.add_argument("markers", nargs="+", metavar="MARKER", help="IHC marker, for example CD8.")
    init.set_defaults(_utility="init")
    check = subparsers.add_parser("check", help="Check a study's names, pairs, magnification and tools.")
    check.add_argument("study", metavar="STUDY", help="Folder made by rocqipath init.")
    check.set_defaults(_utility="check")
    for workflow in list_workflows():
        _add_workflow(subparsers, workflow, show_all)
    return parser


def _run_init(args: argparse.Namespace) -> int:
    """Make the study folders and say what goes where."""
    from rocqipath.study import init_study

    init_study(args.study, args.markers)
    print(f"Study folder ready: {args.study}\n")
    for marker in args.markers:
        print(f"  slides/{marker}/he/    <sample>_he.<ext>     H&E slides")
        print(f"  slides/{marker}/ihc/   <sample>_ihc.<ext>    {marker} slides of the same samples")
        print(f"  slides/{marker}/pred/  <sample>_pred.<ext>   predicted slides (optional)")
    print("  results/")
    print(f"\nCopy or link your slides there, then run: rocqipath check {shlex.quote(args.study)}")
    return 0


def _run_check(args: argparse.Namespace) -> int:
    """Print what `check_study` found and the align command once nothing is wrong."""
    from rocqipath.study import check_study

    report = check_study(args.study)
    print("Slides")
    for line in report.slides or ["none could be read"]:
        print(f"  {line}")
    print("\nTools in this environment")
    for line in report.tools:
        print(f"  {line}")
    print()
    for line in report.problems:
        print(f"PROBLEM  {line}")
    for line in report.warnings:
        print(f"WARNING  {line}")
    print(
        f"{report.pairs} complete pairs, {len(report.problems)} problems, {len(report.warnings)} warnings. "
        "Only names and metadata were read, not the images."
    )
    if report.problems:
        return 1
    root = Path(args.study)
    command = ["rocqipath", "align", str(root / "slides"), str(root / "results")]
    command += ["--reference-name", "he", "--moving-name", "ihc"]
    if report.align_backend == "tia":
        command += ["--backend", "tia"]
    print(f"\nNext:\n  {shlex.join(command)}")
    return 0


def _run_utility(args: argparse.Namespace) -> int:
    """Run ``list``, ``info``, ``init`` or ``check`` and return the exit code."""
    if args._utility == "init":
        return _run_init(args)
    if args._utility == "check":
        return _run_check(args)
    if args._utility == "list":
        from rocqipath.utils.extras import readiness
        from rocqipath.registry import list_workflows

        rows = [(workflow.cli_name, readiness(workflow), workflow.summary) for workflow in list_workflows()]
        width = max(len(status) for _name, status, _summary in rows)
        for name, status, summary in rows:
            print(f"{name:<24} {status:<{width}} {summary}")
        return 0
    from rocqipath._internal.validation import recorded_mpp
    from rocqipath.io.slide import open_slide

    with open_slide(args.slide) as slide:
        properties = slide.properties
        print(f"file        : {args.slide}")
        print(f"dimensions  : {slide.dimensions[0]} x {slide.dimensions[1]}")
        print(f"levels      : {len(slide.level_downsamples)} {tuple(round(d, 2) for d in slide.level_downsamples)}")
        print(f"objective   : {properties.get('openslide.objective-power', 'unknown')}")
        mpp, raw = recorded_mpp(properties), properties.get("openslide.mpp-x")
        unknown = f"unknown (file says {raw}, not a scanner pixel size)" if raw else "unknown"
        print(f"microns/px  : {mpp or unknown}")
    return 0


def _run_workflow(args: argparse.Namespace) -> int:
    """Run the chosen workflow, print what it produced and return the exit code."""
    from rocqipath.registry import get_workflow

    workflow = get_workflow(args._workflow)
    params = {
        key: value for key, value in vars(args).items()
        if not key.startswith("_") and key not in {"inputs", "output_dir", "command", "version"}
    }
    if args._config_file is not None:
        params["config"] = workflow.config.from_toml(args._config_file)
    inputs = args.inputs if len(args.inputs) > 1 else args.inputs[0]
    result = workflow.function(inputs, args.output_dir, **params)
    roles: Dict[str, int] = {}
    for item in result:
        roles[item.role] = roles.get(item.role, 0) + 1
    produced = ", ".join(f"{count} {role}" for role, count in sorted(roles.items())) or "nothing"
    print(f"\n{workflow.cli_name}: produced {produced} in {result.output_dir}")
    if result.warning:
        print(f"rocqipath {workflow.cli_name}: error: {result.warning}", file=sys.stderr)
        return 1
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    """Parse arguments and run a workflow or utility command.

    Args:
        argv (Optional[List[str]]):
            Arguments without the program name; ``None`` reads ``sys.argv``.

    Returns:
        int:
            Exit code, see the module description. Output piped into a command
            that closes early (such as ``head``) counts as success.

    """
    try:
        # stderr, so that piped output such as `rocqipath list > file` stays clean.
        line = "=" * 60
        print(f"\n{line}\nInitializing RocqiPath...\n{line}\n", file=sys.stderr, flush=True)
        return _main(argv)
    except BrokenPipeError:  # output piped into e.g. `head`; exit quietly
        import os

        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


def _main(argv: Optional[List[str]]) -> int:
    """Parse ``argv`` and dispatch; errors become a one-line message and exit code 1."""
    argv = list(sys.argv[1:] if argv is None else argv)
    show_all = "--help-all" in argv
    if show_all:
        argv = [arg if arg != "--help-all" else "--help" for arg in argv]
    parser = build_parser(show_all=show_all)
    args = parser.parse_args(argv)
    if args.version:
        from rocqipath import __version__

        print(__version__)
        return 0
    if args.command is None:
        parser.print_help()
        return 2
    from rocqipath._internal.logging import hide_warnings, set_log_level

    if getattr(args, "_debug", False):
        set_log_level("INFO")
    try:
        with hide_warnings():
            return _run_utility(args) if hasattr(args, "_utility") else _run_workflow(args)
    except Exception as exc:  # present errors as messages, not tracebacks
        if getattr(args, "_debug", False):
            raise
        print(f"rocqipath {args.command}: error: {exc}", file=sys.stderr)
        return 1


__all__ = ["build_parser", "main"]
