#!/usr/bin/env python3
"""Generate one single-file standalone script per RocqiPath workflow.

Each script in ``scripts/standalone/`` carries a verbatim copy of every
RocqiPath module its workflow needs, so it runs with only the workflow's
third-party dependencies installed (no ``pip install rocqipath``). The copies
are generated, never hand-edited: change the package, then run::

    python scripts/build_standalone.py          # rewrite the scripts
    python scripts/build_standalone.py --check  # fail if any is out of date

``tests/test_standalone_scripts.py`` runs ``--check`` in CI, so a library
change that is not regenerated fails the build instead of drifting.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import importlib.util
import inspect
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "src" / "rocqipath"
OUT_DIR = ROOT / "scripts" / "standalone"
# Workflows that already have a hand-maintained standalone script elsewhere.
SKIP = {"extract_tissue"}

sys.path.insert(0, str(ROOT / "src"))
import rocqipath  # noqa: E402
from rocqipath._internal.base_config import docstring_parameters, field_schema  # noqa: E402
from rocqipath.registry import list_workflows  # noqa: E402

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]


def _source_path(module: str) -> Path:
    parts = module.split(".")[1:]
    package = PACKAGE_DIR.joinpath(*parts, "__init__.py")
    return package if package.exists() else PACKAGE_DIR.joinpath(*parts).with_suffix(".py")


def _is_package(module: str) -> bool:
    return _source_path(module).name == "__init__.py"


def _exists(module: str) -> bool:
    return module.split(".")[0] == "rocqipath" and _source_path(module).exists()


def _lazy_target(package: str, name: str) -> str | None:
    """Return the module a package's lazy ``__getattr__`` imports for ``name``."""
    getattr_fn = getattr(importlib.import_module(package), "__getattr__", None)
    if getattr_fn is None:
        return None
    exports = inspect.getclosurevars(getattr_fn).nonlocals.get("exports", {})
    target = exports.get(name)
    if target is None:
        return None
    return importlib.util.resolve_name(target, package) if target.startswith(".") else target


def _imports(module: str, nodes: List[ast.AST]) -> Set[str]:
    """RocqiPath modules imported anywhere inside ``nodes``."""
    found: Set[str] = set()
    package = module if _is_package(module) else module.rpartition(".")[0]
    for node in (n for top in nodes for n in ast.walk(top)):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package
                for _ in range(node.level - 1):
                    anchor = anchor.rpartition(".")[0]
                base = f"{anchor}.{base}".rstrip(".")
            if not base.startswith("rocqipath"):
                continue
            found.add(base)
            for alias in node.names:
                if _exists(f"{base}.{alias.name}"):
                    found.add(f"{base}.{alias.name}")
                elif _is_package(base) and (target := _lazy_target(base, alias.name)):
                    found.add(target)
    return {m for m in found if m.startswith("rocqipath") and _exists(m)}


def _api_roots(function_name: str) -> Set[str]:
    """``api.py``'s top-level imports plus those inside one workflow and its helpers."""
    tree = ast.parse(_source_path("rocqipath.api").read_text(encoding="utf-8"))
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    used, queue = set(), [function_name]
    while queue:
        name = queue.pop()
        if name in used:
            continue
        used.add(name)
        queue.extend(
            n.id for n in ast.walk(functions[name]) if isinstance(n, ast.Name) and n.id in functions
        )
    return _imports("rocqipath.api", top + [functions[n] for n in used])


def module_closure(function_name: str) -> List[str]:
    """Every RocqiPath module one workflow can import, in a stable order."""
    queue = sorted(_api_roots(function_name) | {"rocqipath", "rocqipath.api", "rocqipath._internal.logging"})
    needed: Set[str] = set()
    while queue:
        module = queue.pop()
        if module in needed:
            continue
        needed.add(module)
        parts = module.split(".")
        queue += [".".join(parts[:i]) for i in range(1, len(parts))]
        if module != "rocqipath.api":  # api is rooted per workflow in _api_roots
            tree = ast.parse(_source_path(module).read_text(encoding="utf-8"))
            # registry imports rocqipath.api only to register the workflows.
            queue += sorted(_imports(module, [tree]) - {"rocqipath.api"})
    return sorted(needed)


def _extra_requirements(extra: str) -> List[str]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    optional = pyproject["project"]["optional-dependencies"]
    return pyproject["project"]["dependencies"] + optional.get(extra, [])


def _plain(text: str) -> str:
    for markup in ("``", ":func:", ":class:", ":meth:"):
        text = text.replace(markup, "")
    return " ".join(text.replace("`", "").split())


def _help(entry: Dict[str, Any]) -> str:
    text = _plain(entry["help"] or "")
    if entry["default"] not in (None, "", [], {}):
        text += f" (default: {entry['default']})"
    return text.replace("%", "%%")


def _argument(entry: Dict[str, Any], prefix: str = "") -> List[str]:
    """``parser.add_argument(...)`` lines for one config field."""
    kind = entry["type"]
    if kind == "config":
        lines = []
        for sub in entry["fields"]:
            lines += _argument(sub, prefix=f"{prefix}{entry['name']}.")
        return lines
    flag = "--" + prefix + entry["name"].replace("_", "-")
    dest = prefix.replace(".", "__") + entry["name"]
    args = [repr(flag), f"dest={dest!r}"]
    if kind == "bool":
        args.append("action=argparse.BooleanOptionalAction")
    elif kind == "choice":
        args.append(f"choices={list(entry['choices'])!r}")
    elif kind in {"int", "float", "str"}:
        args += [f"type={kind}", f"metavar={kind.upper()!r}"]
    elif kind == "list" and entry.get("items") in {"int", "float", "str"}:
        nargs = entry.get("length") or "+"
        args += [f"type={entry['items']}", f"nargs={nargs!r}", f"metavar={entry['items'].upper()!r}"]
    else:  # mappings, lists of configs, arbitrary objects
        args += ["type=json.loads", "metavar='JSON'"]
    args.append(f"help={_help(entry)!r}")
    return ["    settings.add_argument(", *[f"        {a}," for a in args], "    )"]


def _embed(module: str) -> str:
    source = _source_path(module).read_text(encoding="utf-8")
    if "'''" in source or source.rstrip("\n").endswith("\\"):
        raise ValueError(f"{module} cannot be embedded in a raw triple-quoted string")
    return f"    {module!r}: ({_is_package(module)}, r'''{source}'''),"


TEMPLATE = '''#!/usr/bin/env python3
"""{summary}

Standalone equivalent of ``rocqipath {cli}``. It carries its own copy of the
RocqiPath {version} modules it needs, so RocqiPath itself does not have to be
installed.

GENERATED by ``scripts/build_standalone.py``; do not edit by hand. Change the
package and regenerate, or CI will fail.

Dependencies
------------
Python 3.10 or 3.11 and::

    pip install {requirements}

Examples
--------
    python rocqipath_{name}.py {example} --output-dir ./results

    python rocqipath_{name}.py --help
"""

from __future__ import annotations

import argparse
import importlib.abc
import importlib.util
import json
import linecache
import sys
from typing import List, Optional

_VERSION = "{version}"

# -----------------------------------------------------------------------------
# Embedded RocqiPath modules (verbatim copies of src/rocqipath)
# -----------------------------------------------------------------------------

_MODULES = {{
{modules}
}}


class _EmbeddedRocqiPath(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Serve ``rocqipath`` from ``_MODULES`` so an installed copy is never mixed in."""

    def find_spec(self, name, path=None, target=None):
        if name != "rocqipath" and not name.startswith("rocqipath."):
            return None
        if name not in _MODULES:
            raise ModuleNotFoundError(f"{{name}} is not part of this standalone script", name=name)
        return importlib.util.spec_from_loader(name, self, is_package=_MODULES[name][0])

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        is_package, source = _MODULES[module.__name__]
        filename = f"<rocqipath standalone: {{module.__name__}}>"
        module.__file__ = filename
        if is_package:
            module.__path__ = []
        # Register the source so tracebacks show the embedded lines.
        linecache.cache[filename] = (len(source), None, source.splitlines(True), filename)
        exec(compile(source, filename, "exec"), module.__dict__)
        if module.__name__ == "rocqipath":
            module.__version__ = _VERSION


sys.meta_path.insert(0, _EmbeddedRocqiPath())

# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser; omitted settings keep the library defaults."""
    parser = argparse.ArgumentParser(
        description={description!r},
        argument_default=argparse.SUPPRESS,
    )
    parser.add_argument("inputs", nargs="+", metavar="INPUT", help={input_help!r})
    parser.add_argument(
        "--output-dir", default=".", help="Output root (default: '.')"
    )
{options}    settings = parser.add_argument_group("settings ({config})")
{settings}
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Run the workflow and return a process exit code."""
    args = vars(build_parser().parse_args(argv))
    inputs = args.pop("inputs")
    output_dir = args.pop("output_dir")
    from rocqipath._internal.logging import logger
    from rocqipath.api import {function}

    try:
        result = {function}(inputs if len(inputs) > 1 else inputs[0], output_dir, **args)
    except Exception as exc:
        logger.error(str(exc))
        return 1
    roles = {{}}
    for item in result:
        roles[item.role] = roles.get(item.role, 0) + 1
    produced = ", ".join(f"{{n}} {{role}}" for role, n in sorted(roles.items())) or "nothing"
    logger.info(f"Complete: {{produced}} in {{result.output_dir}}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def render(workflow) -> str:
    """Return the full text of one workflow's standalone script."""
    documented = docstring_parameters(workflow.function)
    options = "".join(
        f"    parser.add_argument({'--' + o.replace('_', '-')!r}, dest={o!r}, metavar='PATH', "
        f"help={_plain(documented.get(o, '').split(chr(10) + chr(10))[0])!r})\n"
        for o in workflow.options
    )
    settings: List[str] = []
    for entry in field_schema(workflow.config):
        settings += _argument(entry)
    return TEMPLATE.format(
        summary=workflow.summary,
        cli=workflow.cli_name,
        name=workflow.name,
        version=rocqipath.__version__,
        requirements=" ".join(f'"{r}"' for r in _extra_requirements(workflow.extra)),
        example="INPUT [INPUT ...]",
        modules="\n".join(_embed(m) for m in module_closure(workflow.name)),
        description=workflow.summary,
        input_help=f"Input: {workflow.inputs.kind}.",
        options=options,
        config=workflow.config.__name__,
        settings="\n".join(settings),
        function=workflow.name,
    )


def expected_files() -> Dict[Path, str]:
    """Every generated script path mapped to its expected text."""
    return {
        OUT_DIR / f"rocqipath_{w.name}.py": render(w) for w in list_workflows() if w.name not in SKIP
    }


def main() -> int:
    """Write the scripts, or with ``--check`` report any that are stale."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="Fail if a script is out of date.")
    args = parser.parse_args()
    files = expected_files()
    stale = [p for p, text in files.items() if not p.exists() or p.read_text(encoding="utf-8") != text]
    extra = sorted(set(OUT_DIR.glob("rocqipath_*.py")) - set(files))
    if args.check:
        for path in stale + extra:
            print(f"out of date: {path.relative_to(ROOT)}", file=sys.stderr)
        if stale or extra:
            print("run: python scripts/build_standalone.py", file=sys.stderr)
        return 1 if stale or extra else 0
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for path in extra:
        path.unlink()
    for path, text in files.items():
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path.relative_to(ROOT)} ({len(text.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
