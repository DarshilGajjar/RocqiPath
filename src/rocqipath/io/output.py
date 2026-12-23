"""Where results are written: ``<output_dir>/<module>/<item>/``.

Every workflow puts its files two folders below the output folder the user
chose, for example ``results/tissue_extraction/slide_01/``. `safe_name` turns
slide names into folder names that work on every system, so ``Case 1`` becomes
``Case_1``. Use it whenever such a path is built again.

"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Union

__all__ = ["OutputLayout", "safe_name"]


def safe_name(value: str) -> str:
    """Return a filesystem-safe name while preserving readable identifiers.

    Args:
        value (str):
            Name to clean. Runs of characters other than letters, digits, ``.``,
            ``_`` and ``-`` become ``_``.

    Returns:
        str:
            The cleaned name without leading or trailing dots and underscores.

    Raises:
        ValueError:
            If nothing is left of the name.

    Examples:
        >>> safe_name("Case 1 (H&E)")
        'Case_1_H_E'

    """
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("._")
    if not cleaned:
        raise ValueError("Output name becomes empty after sanitization")
    return cleaned


@dataclass(frozen=True)
class OutputLayout:
    """Build the ``<root>/<module>/<item>`` folders of one output root.

    All files of one slide or case live together in its item folder.

    Args:
        root (str or pathlib.Path):
            Output folder chosen by the user.

    Examples:
        >>> OutputLayout("out").item_dir("alignment", "case 1", create=False).name
        'case_1'

    """

    root: Union[str, Path]

    def module_dir(self, module_name: str, *, create: bool = True) -> Path:
        """Return ``<root>/<module_name>`` and optionally create it.

        Args:
            module_name (str):
                Subfolder name; it is passed through :func:`safe_name`.
            create (bool):
                Create the folder when missing.

        Returns:
            Path:
                Absolute path of ``<root>/<module_name>``.

        """
        path = Path(self.root).expanduser().resolve() / safe_name(module_name)
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def item_dir(self, module_name: str, item_name: str, *, create: bool = True) -> Path:
        """Return ``<root>/<module_name>/<item_name>`` and optionally create it.

        Args:
            module_name (str):
                Module subfolder name.
            item_name (str):
                Item subfolder name; both are passed through :func:`safe_name`.
            create (bool):
                Create the folders when missing.

        Returns:
            Path:
                Absolute path of ``<root>/<module_name>/<item_name>``.

        """
        path = self.module_dir(module_name, create=create) / safe_name(item_name)
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path
