"""Uncaught exceptions must reach the log, not only the terminal."""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Iterator

import pytest

from core.exception_log import install_exception_logging


@pytest.fixture(autouse=True)
def _restore_hooks() -> Iterator[None]:
    before = sys.excepthook, threading.excepthook
    install_exception_logging()
    yield
    sys.excepthook, threading.excepthook = before


def test_main_thread_exception_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR, logger="uncaught"):
        try:
            raise RuntimeError("boom in a slot")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())  # type: ignore[arg-type]
    assert "Uncaught exception" in caplog.text
    assert "RuntimeError: boom in a slot" in caplog.text


def test_thread_exception_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    def fail() -> None:
        raise ValueError("boom in a thread")

    with caplog.at_level(logging.ERROR, logger="uncaught"):
        thread = threading.Thread(target=fail, name="worker-1")
        thread.start()
        thread.join()
    assert "worker-1" in caplog.text
    assert "ValueError: boom in a thread" in caplog.text
