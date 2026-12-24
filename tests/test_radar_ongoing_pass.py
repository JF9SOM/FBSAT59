"""Tests for MainWindow._ongoing_pass_for_radar (in-progress pass ignores Min El)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from ui.main_window import MainWindow


def _fake(predictor: Any) -> Any:
    return SimpleNamespace(_pass_predictor=predictor, _radar_ongoing_cache=None)


def test_uses_min_el_zero_and_caches_until_los() -> None:
    now = datetime.now(UTC)
    current = SimpleNamespace(aos=now - timedelta(minutes=3), los=now + timedelta(minutes=5))
    calls: list[float | None] = []

    def get_current_pass(norad: int, at: datetime, min_elevation_deg: float | None = None) -> Any:
        calls.append(min_elevation_deg)
        return current

    fake = _fake(SimpleNamespace(get_current_pass=get_current_pass))
    assert MainWindow._ongoing_pass_for_radar(fake, 47945, now) is current
    assert MainWindow._ongoing_pass_for_radar(fake, 47945, now + timedelta(seconds=1)) is current
    assert calls == [0.0]  # second call served from the cache


def test_none_when_no_pass_and_predictor_missing() -> None:
    now = datetime.now(UTC)
    none_pred = SimpleNamespace(get_current_pass=lambda norad, at, min_elevation_deg=None: None)
    assert MainWindow._ongoing_pass_for_radar(_fake(none_pred), 1, now) is None
    assert MainWindow._ongoing_pass_for_radar(_fake(None), 1, now) is None
