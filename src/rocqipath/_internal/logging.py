"""Logging shared by every workflow.

All messages go to the ``rocqipath`` logger:

* to the console: progress and errors. Warnings are hidden until `set_log_level`
  is called;
* to a log file inside the output folder for workflows that call
  `configure_logging`, warnings included. The file is closed when the run ends.

During a run (`hide_warnings`) Python warnings and the logged warnings of other
libraries are hidden as well. Errors are always shown.

Importing this module gives the root logger a console handler if the host
program has none, and silences libvips messages below ERROR.

"""

from __future__ import annotations

import logging
import sys
import warnings
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

__all__ = [
    "add_log_file",
    "close_log_files",
    "configure_logging",
    "hide_warnings",
    "logger",
    "set_log_level",
    "warnings_shown",
]

_FORMAT = "%(asctime)s | %(levelname)-8s | %(message)s"
logging.basicConfig(level=logging.INFO, format=_FORMAT, datefmt="%H:%M:%S")

# Keep noisy libvips/pyvips diagnostic messages out of the console.
# Genuine pyvips errors are still allowed through.
logging.getLogger("pyvips").setLevel(logging.ERROR)

logger = logging.getLogger("rocqipath")
# basicConfig does nothing when the host program set up logging first; without
# its own level the logger would then drop INFO messages, also from log files.
logger.setLevel(logging.INFO)
_FILE_HANDLERS: dict[Path, logging.FileHandler] = {}
_show_warnings = False
_running = 0


def _passes(record: logging.LogRecord) -> bool:
    """Return whether the console may show ``record``; during a run other libraries' warnings are held back too."""
    ours = record.name.split(".")[0] == "rocqipath"
    return _show_warnings or record.levelno != logging.WARNING or not (ours or _running)


def _filter_console() -> None:
    """Put the warning filter on the handlers that write to the terminal; log files keep warnings."""
    for handler in logging.getLogger().handlers:
        if getattr(handler, "stream", None) in (sys.stdout, sys.stderr):
            handler.addFilter(_passes)


_filter_console()


def warnings_shown() -> bool:
    """Return whether the user asked to see warnings by calling `set_log_level`."""
    return _show_warnings


@contextmanager
def hide_warnings() -> Iterator[None]:
    """Hide Python warnings and other libraries' logged warnings inside the block.

    Every workflow runs inside this. It does nothing after `set_log_level`. The
    filters of the surrounding program are restored at the end.

    """
    global _running
    if _show_warnings:
        yield
        return
    _filter_console()  # the host program may have added handlers since the import
    _running += 1
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            yield
    finally:
        _running -= 1


def set_log_level(level: str) -> None:
    """Choose which messages are shown, warnings included.

    Warnings are hidden until this is called. Afterwards ``level`` alone decides,
    so ``INFO`` shows progress and warnings.

    Args:
        level (str):
            Level name such as ``info`` or ``DEBUG`` (case-insensitive).
            ``WARNING`` shows warnings and errors without progress messages,
            ``ERROR`` errors only, ``DEBUG`` the most.

    Raises:
        ValueError:
            Unknown level name.

    Examples:
        >>> import rocqipath as rp
        >>> rp.set_log_level("INFO")  # show warnings too

    """
    numeric_level = logging.getLevelName(level.upper())
    if not isinstance(numeric_level, int):
        raise ValueError(f"Unknown log level: {level!r}")
    global _show_warnings
    _show_warnings = True
    logger.setLevel(numeric_level)
    for handler in logger.handlers:
        handler.setLevel(numeric_level)


def add_log_file(path: str | Path, *, level: str = "DEBUG") -> None:
    """Add or replace a UTF-8 file handler for ``path``.

    Args:
        path (str | Path):
            Log file; its parent folders are created. A handler already writing to
            this path is closed and replaced.
        level (str):
            Lowest level written to the file. Messages below the logger's own level
            (INFO unless changed with `set_log_level`) never reach the file.

    """
    resolved = Path(path).expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    previous = _FILE_HANDLERS.pop(resolved, None)
    if previous is not None:
        logger.removeHandler(previous)
        previous.close()

    handler = logging.FileHandler(resolved, encoding="utf-8")
    handler.setLevel(level.upper())
    handler.setFormatter(logging.Formatter(_FORMAT, datefmt="%Y-%m-%d %H:%M:%S"))
    logger.addHandler(handler)
    _FILE_HANDLERS[resolved] = handler


def close_log_files(folder: Path) -> None:
    """Close the log files inside ``folder`` and stop writing to them.

    Each workflow run ends with this call on its output folder, so later runs do
    not write to its log and the folder can be moved or deleted. Log files of
    runs still going on in other folders stay open. Runs going on at the same
    time in one process share the logger, so each log then holds the messages of
    both.

    Args:
        folder (Path):
            Absolute output folder of the finished run.

    """
    for path in [p for p in _FILE_HANDLERS if p.is_relative_to(folder)]:
        handler = _FILE_HANDLERS.pop(path)
        logger.removeHandler(handler)
        handler.close()


def configure_logging(
    save_dir: str | Path | None = None,
    *,
    file_level: str = "DEBUG",
    log_filename: str = "rocqipath.log",
) -> None:
    """Add a pipeline's log file to its output folder.

    Args:
        save_dir (str | Path | None):
            Folder for the log file; ``None`` adds none.
        file_level (str):
            Lowest level written to the file.
        log_filename (str):
            Name of the log file inside ``save_dir``.

    """
    if save_dir is not None:
        add_log_file(Path(save_dir) / log_filename, level=file_level)