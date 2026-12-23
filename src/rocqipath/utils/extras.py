"""Which importable modules each ``pip install rocqipath[<extra>]`` provides.

``rocqipath list`` and ``rocqipath check`` use these tables to report whether a workflow
can run:

1. `EXTRA_MODULES` names the modules of every extra. It mirrors
   ``[project.optional-dependencies]`` in ``pyproject.toml``; change both
   together.
2. `BACKEND_EXTRAS` names the workflow settings that switch to a backend with
   other requirements.
3. `missing_extras` combines both for one set of settings, and `readiness`
   turns the answer into the status text shown to the user.

"""

from __future__ import annotations

import importlib
import importlib.util
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Tuple

if TYPE_CHECKING:
    from rocqipath.registry import Workflow

#: Extra name mapped to the top-level modules it must make importable.
EXTRA_MODULES: Dict[str, Tuple[str, ...]] = {
    "extraction": ("numpy", "cv2", "pyvips", "openslide", "PIL", "tqdm"),
    "semantic": ("tiatoolbox", "zarr"),
    "tia": ("numpy", "cv2", "pyvips", "openslide", "PIL", "tqdm", "tiatoolbox"),
    "valis": ("numpy", "cv2", "pyvips", "openslide", "PIL", "tqdm", "valis", "torch", "matplotlib"),
    "stain": ("numpy", "cv2", "tiatoolbox"),
    "ihc": ("numpy", "cv2", "openslide", "skimage", "tqdm", "PIL", "matplotlib", "openpyxl"),
    "cellpose": ("numpy", "cv2", "openslide", "skimage", "tqdm", "PIL", "matplotlib", "openpyxl", "cellpose"),
    "viz": ("numpy", "cv2", "matplotlib", "PIL"),
}

#: Workflow name mapped to the setting that picks its backend and the extras
#: each value needs. Any other value needs the workflow's own ``extra``.
BACKEND_EXTRAS: Dict[str, Tuple[str, Dict[str, Tuple[str, ...]]]] = {
    "align": ("backend", {"tia": ("tia",)}),
    "extract_tissue": ("detector", {"semantic": ("extraction", "semantic")}),
    "extract_tma": ("detector", {"semantic": ("extraction", "semantic")}),
    "quantify_ihc": ("detector", {"threshold": ("ihc",)}),
}

#: Modules wrapping native libraries: finding the package is not enough,
#: the shared library must load too.
_NATIVE = {"pyvips", "openslide"}


def module_available(name: str) -> bool:
    """Return whether ``name`` imports, loading native libraries when relevant.

    Args:
        name (str):
            Top-level module name, e.g. ``pyvips``. Modules with native libraries
            are actually imported, so a missing library counts as unavailable.

    Returns:
        bool:
            ``True`` when the module can be imported; any error during the check
            gives ``False``.

    """
    try:
        if importlib.util.find_spec(name) is None:
            return False
        if name in _NATIVE:
            importlib.import_module(name)
        return True
    except Exception:
        return False


def missing_modules(extra: str) -> List[str]:
    """Modules of ``extra`` that cannot be imported in this environment.

    Args:
        extra (str):
            Key of ``EXTRA_MODULES``, e.g. ``valis``. An unknown key raises
            ``KeyError``.

    Returns:
        List[str]:
            Names from the extra that cannot be imported, in table order; empty when
            all import.

    """
    return [name for name in EXTRA_MODULES[extra] if not module_available(name)]


def missing_extras(workflow: Workflow, settings: Mapping[str, Any]) -> List[str]:
    """Extras a run with these settings needs but cannot import.

    Args:
        workflow (Workflow):
            Registered workflow.
        settings (Mapping[str, Any]):
            Settings that differ from the defaults; ``{}`` describes a default run.

    Returns:
        List[str]:
            Extra names to install, empty when the run can start.

    """
    field, backends = BACKEND_EXTRAS.get(workflow.name, ("", {}))
    needed = backends.get(settings.get(field), (workflow.extra,))
    return [extra for extra in needed if missing_modules(extra)]


def ready_backends(workflow: Workflow) -> List[str]:
    """Non-default backends of a workflow that can run in this environment.

    Args:
        workflow (Workflow):
            Registered workflow.

    Returns:
        List[str]:
            Settings to pass, such as ``["backend=tia"]``.

    """
    field, backends = BACKEND_EXTRAS.get(workflow.name, ("", {}))
    return [f"{field}={value}" for value in backends if not missing_extras(workflow, {field: value})]


def readiness(workflow: Workflow) -> str:
    """Say whether a default run of a workflow can start, and which backends can.

    Args:
        workflow (Workflow):
            Registered workflow.

    Returns:
        str:
            ``"ready"`` or ``"needs rocqipath[<extra>]"`` for the default
            settings, followed by every other backend that is ready.

    Examples:
        >>> from rocqipath.registry import get_workflow
        >>> readiness(get_workflow("align"))  # doctest: +SKIP
        'needs rocqipath[valis]; backend=tia ready'

    """
    missing = ", ".join(f"rocqipath[{extra}]" for extra in missing_extras(workflow, {}))
    status = f"needs {missing}" if missing else "ready"
    return "; ".join([status, *(f"{backend} ready" for backend in ready_backends(workflow))])


__all__ = [
    "BACKEND_EXTRAS",
    "EXTRA_MODULES",
    "missing_extras",
    "missing_modules",
    "module_available",
    "readiness",
    "ready_backends",
]
