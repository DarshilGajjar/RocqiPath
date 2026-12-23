"""Turn whatever a user passes as ``inputs`` into a list of items.

Every workflow receives its inputs as `rocqipath.Item` objects:

* a file or folder path becomes one item with role ``"input"``;
* a `rocqipath.Result` contributes its items;
* a folder holding a ``rocqipath.json`` run manifest contributes the items
  recorded there, when the workflow accepts items from earlier runs.

When a workflow declares the roles it accepts (``InputSpec.roles``), items
from results and manifests are filtered to those roles, so passing the
output of ``rp.align`` to ``rp.quantify_ihc`` counts the aligned slides and
ignores the QC figures. This is what lets workflows chain.

"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, List, Sequence

from rocqipath.io.manifest import RUN_MANIFEST, read_run_manifest

#: Role given to plain paths passed by the user.
INPUT_ROLE = "input"


def _items_from(value: Any, roles: Sequence[str]) -> tuple[List[Any], str | None]:
    """Turn one input element into items.

    Args:
        value (Any):
            Path, `rocqipath.Result` or `rocqipath.Item`.
        roles (Sequence[str]):
            Roles the workflow accepts. When empty the workflow works on
            folders, so a folder is passed on even if it holds a run manifest.

    Returns:
        tuple:
            ``(items, description)``. The description names the earlier run the
            items come from, and is ``None`` for plain paths.

    """
    from rocqipath.registry import Item, Result

    if isinstance(value, Result):
        return list(value.items), f"the {value.workflow} result"
    if isinstance(value, Item):
        return [value], f"the {value.role} item"
    path = Path(value).expanduser()
    if roles and path.is_dir() and (path / RUN_MANIFEST).is_file():
        results = read_run_manifest(path)
        names = " and ".join(result.workflow for result in results) or "an empty"
        return [item for result in results for item in result.items], f"the {names} output"
    return [Item(sample_id=path.stem, role=INPUT_ROLE, path=path.resolve())], None


def resolve_inputs(inputs: Any, roles: Sequence[str] = ()) -> List[Any]:
    """Resolve a workflow's ``inputs`` argument into items.

    Paths are checked here, before any work starts, so a typing mistake stops
    the run at once.

    Args:
        inputs (path, Result, Item, or a list of them):
            What the user passed.
        roles (sequence of str):
            Roles the workflow accepts from recorded runs. When empty, all
            items of a `Result` are accepted and folders are used as they are.

    Returns:
        list of Item:
            Items in the order given. Plain paths keep role ``"input"``.

    Raises:
        FileNotFoundError:
            If a path does not exist.
        ValueError:
            If a recorded run holds none of the accepted roles.

    """
    from rocqipath.registry import Item, Result

    elements: Iterable[Any] = (
        [inputs] if isinstance(inputs, (str, Path, Result, Item)) else list(inputs)
    )
    resolved: List[Any] = []
    for element in elements:
        items, recorded = _items_from(element, roles)
        if recorded and roles:
            accepted = [item for item in items if item.role in roles]
            if not accepted:
                found = sorted({item.role for item in items}) or ["nothing"]
                raise ValueError(
                    f"{recorded} holds {', '.join(found)} files; this workflow needs "
                    f"one of: {', '.join(roles)}"
                )
            items = accepted
        missing = [str(item.path) for item in items if not Path(item.path).exists()]
        if missing:
            raise FileNotFoundError(f"input not found: {', '.join(missing)}")
        resolved.extend(items)
    return resolved


__all__ = ["INPUT_ROLE", "resolve_inputs"]
