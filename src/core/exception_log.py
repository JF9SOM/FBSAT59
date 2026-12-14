"""Record uncaught exceptions in the application log.

An exception raised inside a Qt slot (selecting a satellite, a timer tick) does not stop the
application: PySide hands it to ``sys.excepthook``, whose default only prints to the terminal.
The log file then shows nothing although the handler was cut off half-way. These hooks send
such exceptions through ``logging``, which writes to both the terminal and the log file.
"""

from __future__ import annotations

import logging
import sys
import threading
from types import TracebackType

logger = logging.getLogger("uncaught")


def _log_exception(
    exc_type: type[BaseException],
    exc: BaseException,
    traceback: TracebackType | None,
) -> None:
    """``sys.excepthook`` replacement; Ctrl+C keeps its default behaviour."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, traceback)
        return
    logger.error("Uncaught exception", exc_info=(exc_type, exc, traceback))


def _log_thread_exception(args: threading.ExceptHookArgs) -> None:
    """``threading.excepthook`` replacement for exceptions ending a background thread."""
    if issubclass(args.exc_type, SystemExit):
        return
    name = args.thread.name if args.thread is not None else "?"
    exc = args.exc_value if args.exc_value is not None else args.exc_type()
    logger.error(
        "Uncaught exception in thread %s", name, exc_info=(args.exc_type, exc, args.exc_traceback)
    )


def install_exception_logging() -> None:
    """Log every uncaught exception from now on. Call once, after logging is configured."""
    sys.excepthook = _log_exception
    threading.excepthook = _log_thread_exception
