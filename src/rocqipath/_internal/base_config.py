"""Shared behavior for every typed workflow configuration.

Configs are plain dataclasses that inherit `BaseConfig`, which gives them
dictionary and TOML loading, `BaseConfig.replace` with nested
``backend__field`` overrides, and suggestions for misspelled names.

Their docstrings are the single source of documentation: `field_help` parses
the ``Args:`` section, and `field_schema` combines it with the type hints and
defaults. The command line builds its flags from that
schema, so a documented field needs no further code to appear there.

"""

from __future__ import annotations

import dataclasses
import difflib
import inspect
import re
import sys
import textwrap
import types
import typing
from dataclasses import MISSING, asdict, fields, is_dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Type, TypeVar

ConfigT = TypeVar("ConfigT", bound="BaseConfig")

#: Field metadata marking a setting most users never change; the command line
#: lists it only with ``--help-all``.
ADVANCED = {"advanced": True}

#: Separator for nested overrides: ``valis__max_acceptable_error_um=5``.
NESTED_SEPARATOR = "__"


class BaseConfig:
    """Provide serialization, overrides and schema shared by every config."""

    def __new__(cls, *args: Any, **kwargs: Any) -> "BaseConfig":
        """Remember constructor arguments so `replace` can re-derive fields.

        Some fields are derived during validation (for example
        ``AlignConfig.filename_pattern`` from the role names, or
        ``ExtractPatchesConfig.stride`` from ``patch_size``). Replaying the
        original arguments keeps such fields in sync after a change.

        """
        instance = super().__new__(cls)
        names = [f.name for f in fields(cls) if f.init] if is_dataclass(cls) else []
        raw = dict(zip(names, args))
        raw.update(kwargs)
        object.__setattr__(instance, "_init_values", raw)
        return instance

    def to_dict(self) -> Dict[str, Any]:
        """Serialize this config and nested dataclasses.

        Returns:
            dict:
                Recursively converted field names and values.

        Raises:
            TypeError:
                If a subclass is not a dataclass.

        """
        if not is_dataclass(self):
            raise TypeError("BaseConfig subclasses must be dataclasses")
        return asdict(self)

    @classmethod
    def from_dict(
        cls: Type[ConfigT],
        values: Mapping[str, Any],
    ) -> ConfigT:
        """Construct a config from declared dataclass fields.

        Nested configs may be given as dictionaries; they are converted to
        their declared config class.

        Args:
            values (mapping):
                Field-name mapping passed to the dataclass constructor.

        Returns:
            BaseConfig:
                Instance of the concrete ``cls``.

        Raises:
            TypeError:
                If ``values`` contains an unknown field.

        """
        declared = {field.name for field in fields(cls) if field.init}
        unknown = sorted(set(values) - declared)
        if unknown:
            raise TypeError(_unknown_message(cls, unknown, declared))
        converted = dict(values)
        for name, nested_cls in nested_config_fields(cls).items():
            if isinstance(converted.get(name), Mapping):
                converted[name] = nested_cls.from_dict(converted[name])
        return cls(**converted)

    @classmethod
    def from_toml(cls: Type[ConfigT], path: str | Path) -> ConfigT:
        """Load a config from a TOML file whose keys are field names.

        Args:
            path (str or pathlib.Path):
                TOML file. Nested configs are TOML tables, e.g. ``[valis]``.

        Returns:
            BaseConfig:
                Instance of the concrete ``cls``.

        """
        if sys.version_info >= (3, 11):
            import tomllib
        else:  # pragma: no cover - exercised on Python 3.10
            import tomli as tomllib
        with open(path, "rb") as stream:
            return cls.from_dict(tomllib.load(stream))

    def replace(self: ConfigT, **overrides: Any) -> ConfigT:
        """Return a copy with some fields changed and validation re-run.

        Args:
            **overrides:
                Field values to change. Nested fields use a double underscore,
                for example ``valis__max_acceptable_error_um=5.0``.

        Returns:
            BaseConfig:
                A new, validated instance of the same class.

        Raises:
            TypeError:
                If a key names no field. The message suggests the closest name.

        """
        declared = {field.name for field in fields(self) if field.init}
        direct: Dict[str, Any] = {}
        nested: Dict[str, Dict[str, Any]] = {}
        for key, value in overrides.items():
            head, sep, rest = key.partition(NESTED_SEPARATOR)
            if sep and head in nested_config_fields(type(self)):
                nested.setdefault(head, {})[rest] = value
            elif key in declared:
                direct[key] = value
            else:
                raise TypeError(_unknown_message(type(self), [key], declared))
        for head, values in nested.items():
            current = direct.get(head, getattr(self, head))
            if isinstance(current, Mapping):
                current = nested_config_fields(type(self))[head].from_dict(current)
            direct[head] = current.replace(**values)
        values = dict(self._init_values)
        # Fields assigned after construction differ from a rebuild of the
        # recorded arguments; keep them so `replace` does not undo the edit.
        baseline = type(self).from_dict(self._init_values)
        for f in fields(self):
            if f.init and getattr(self, f.name) != getattr(baseline, f.name):
                values[f.name] = getattr(self, f.name)
        values.update(direct)
        return type(self).from_dict(values)

    def describe(self) -> list[tuple[str, Any]]:
        """Return display-ready fields in declaration order.

        Returns:
            list of tuple of (str, object):
                Title-cased labels paired with current values.

        """
        return [
            (field.name.replace("_", " ").title(), getattr(self, field.name))
            for field in fields(self)
        ]


def _unknown_message(cls: type, unknown: List[str], declared: set) -> str:
    """Explain unknown field names, suggesting the closest declared ones."""
    parts = []
    for name in unknown:
        close = difflib.get_close_matches(name, sorted(declared), n=1)
        hint = f" (did you mean {close[0]!r}?)" if close else ""
        parts.append(f"{name!r}{hint}")
    return f"Unknown {cls.__name__} field(s): {', '.join(parts)}"


@lru_cache(maxsize=None)
def _type_hints(cls: type) -> Dict[str, Any]:
    module = sys.modules.get(cls.__module__)
    return typing.get_type_hints(cls, vars(module) if module else None)


def nested_config_fields(cls: type) -> Dict[str, Type["BaseConfig"]]:
    """Map each field holding a nested config to that config's class.

    Args:
        cls (type):
            Config class to inspect.

    Returns:
        Dict[str, Type['BaseConfig']]:
            Field name mapped to the ``BaseConfig`` subclass found in its type hint
            (directly or inside ``Optional``/``Union``). Plain fields are absent.

    """
    nested: Dict[str, Type[BaseConfig]] = {}
    for name, hint in _type_hints(cls).items():
        for candidate in (hint, *typing.get_args(hint)):
            if isinstance(candidate, type) and issubclass(candidate, BaseConfig):
                nested[name] = candidate
    return nested


_ARGS_HEADER = re.compile(r"^Args:[ \t]*$", re.M)
_ARGS_ENTRY = re.compile(r"^(\w+(?:\s*,\s*\w+)*)\s*(?:\(.*\))?\s*:\s*(.*)$")


def docstring_parameters(obj: Any) -> Dict[str, str]:
    """Parse the ``Args:`` section of any object's docstring.

    Args:
        obj (Any):
            Object whose ``__doc__`` is read.

    Returns:
        dict:
            Parameter name mapped to its description, empty without an
            ``Args:`` section.

    """
    doc = inspect.cleandoc(obj.__doc__ or "")
    header = _ARGS_HEADER.search(doc)
    if header is None:
        return {}
    section = []
    for line in doc[header.end() :].lstrip("\n").splitlines():
        if line.strip() and not line.startswith((" ", "\t")):
            break  # the next section
        section.append(line)
    help_text: Dict[str, List[str]] = {}
    current: List[str] = []
    for line in textwrap.dedent("\n".join(section)).splitlines():
        entry = _ARGS_ENTRY.match(line)
        if entry:
            current = [name.strip() for name in entry.group(1).split(",")]
            for name in current:
                help_text[name] = [entry.group(2)]
        else:
            for name in current:
                help_text[name].append(line[4:] if line.startswith("    ") else line.strip())
    return {name: "\n".join(lines).strip() for name, lines in help_text.items()}


@lru_cache(maxsize=None)
def field_help(cls: type) -> Dict[str, str]:
    """Parse the ``Args:`` sections documenting a config's fields.

    Base classes are read first, so a subclass inherits the documentation of
    fields it does not redescribe. An entry may name several fields
    (``tif_tile, tif_pyramid (bool):``).

    Args:
        cls (type):
            Config class whose docstring documents each field.

    Returns:
        dict:
            Field name mapped to its full description, paragraphs separated
            by blank lines. Fields without documentation are absent.

    """
    merged: Dict[str, str] = {}
    for klass in reversed(cls.__mro__):
        if klass is not object:
            merged.update(docstring_parameters(klass))
    return merged


def summary_line(text: str) -> str:
    """Return the first paragraph of ``text`` as one line.

    Args:
        text (str):
            Text whose first blank-line-separated paragraph is wanted.

    Returns:
        str:
            The first paragraph with all whitespace runs collapsed to single spaces.

    """
    paragraph = text.strip().split("\n\n", 1)[0]
    return " ".join(paragraph.split())


def _is_union(origin: Any) -> bool:
    return origin is typing.Union or origin is getattr(types, "UnionType", None)


def _type_name(hint: Any) -> str:
    origin = typing.get_origin(hint)
    args = [a for a in typing.get_args(hint) if a is not type(None)]
    if origin is typing.Literal:
        return "choice"
    if _is_union(origin) and len(args) == 1:
        return _type_name(args[0])
    if origin in (list, tuple, List, typing.Tuple):
        return "list"
    if origin in (dict, Dict):
        return "mapping"
    if isinstance(hint, type) and issubclass(hint, BaseConfig):
        return "config"
    return {bool: "bool", int: "int", float: "float", str: "str"}.get(hint, "object")


def _item_info(hint: Any) -> Dict[str, Any]:
    """Element type (and fixed length for tuples) of a list-like field."""
    args = [a for a in typing.get_args(hint) if a is not type(None)]
    if _is_union(typing.get_origin(hint)) and len(args) == 1:
        hint = args[0]
    items = [a for a in typing.get_args(hint) if a is not Ellipsis]
    info: Dict[str, Any] = {"items": _type_name(items[0]) if items else "str"}
    if typing.get_origin(hint) is tuple and Ellipsis not in typing.get_args(hint):
        info["length"] = len(items)
    return info


def _choices(hint: Any) -> list | None:
    """Return the values of a ``Literal`` hint (also inside ``Optional``), else ``None``."""
    for candidate in (hint, *typing.get_args(hint)):
        if typing.get_origin(candidate) is typing.Literal:
            return list(typing.get_args(candidate))
    return None


def _default(field: dataclasses.Field) -> Any:
    if field.default is not MISSING:
        value = field.default
    elif field.default_factory is not MISSING:  # type: ignore[misc]
        value = field.default_factory()  # type: ignore[misc]
    else:
        return None
    if isinstance(value, BaseConfig):
        return value.to_dict()
    return value if isinstance(value, (str, int, float, bool, list, tuple, dict, type(None))) else None


def field_schema(cls: Type[BaseConfig]) -> List[Dict[str, Any]]:
    """Describe every field for the generated command line.

    Args:
        cls (type):
            A `BaseConfig` dataclass.

    Returns:
        list of dict:
            One entry per field with ``name``, ``type`` (``bool``, ``int``,
            ``float``, ``str``, ``choice``, ``list``, ``mapping``, ``config`` or
            ``object``), ``default``, ``choices``, ``advanced`` and
            ``help`` (first paragraph). Nested
            configs carry their own schema under ``fields``.

    """
    hints = _type_hints(cls)
    docs = field_help(cls)
    schema = []
    for field in fields(cls):
        if not field.init:
            continue
        hint = hints.get(field.name, Any)
        entry: Dict[str, Any] = {
            "name": field.name,
            "type": _type_name(hint),
            "default": _default(field),
            "choices": _choices(hint),
            "advanced": bool(field.metadata.get("advanced", False)),
            "help": summary_line(docs.get(field.name, "")),
        }
        if entry["type"] == "list":
            entry.update(_item_info(hint))
        if entry["type"] == "config":
            entry["fields"] = field_schema(nested_config_fields(cls)[field.name])
        schema.append(entry)
    return schema


__all__ = [
    "ADVANCED",
    "NESTED_SEPARATOR",
    "BaseConfig",
    "docstring_parameters",
    "field_help",
    "field_schema",
    "nested_config_fields",
    "summary_line",
]
