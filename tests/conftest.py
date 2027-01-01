"""pytest configuration — set Qt offscreen platform before any Qt import."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def _isolated_acars_dir(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep tests from writing to the user's ACARS log and aircraft data."""
    monkeypatch.setenv("FBSAT59_ACARS_DIR", str(tmp_path_factory.mktemp("acars")))
