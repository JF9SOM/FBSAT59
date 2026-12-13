"""Autotrack fires its AOS actions only for passes that reach Min El."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ui.main_window import MainWindow


class _Predictor:
    def __init__(self, current: object | None, low: object | None = None) -> None:
        self._current = current
        self._low = low  # a pass that exists but is below Min El
        self.calls = 0
        self.times: list[Any] = []

    def get_current_pass(
        self, norad: int, now: Any, min_elevation_deg: float | None = None
    ) -> object | None:
        self.calls += 1
        self.times.append(now)
        if min_elevation_deg is None:
            return self._current
        return self._current or self._low


def _fake_window(current: object | None, low: object | None = None) -> Any:
    win = SimpleNamespace(
        _pass_predictor=_Predictor(current, low),
        _autotrack_skipped_pass=None,
        _autotrack_aos_fired=False,
        _autotrack_meteor_record=False,
        _autotrack_iq_record=False,
        _min_pass_el=50.0,
        _at_dialog=SimpleNamespace(set_autotrack_status=lambda *a, **k: None),
        fired=0,
    )

    def on_aos(name: str) -> None:
        win.fired += 1

    win._autotrack_on_aos = on_aos
    win._autotrack_pass_meets_min_el = lambda n: MainWindow._autotrack_pass_meets_min_el(win, n)
    return win


def test_pass_below_min_el_does_not_fire() -> None:
    win = _fake_window(None, low=object())
    assert MainWindow._maybe_fire_autotrack_aos(win, 25544, "ISS", 3.0) is False
    # The verdict is cached: the next tick does not recompute the pass.
    assert MainWindow._maybe_fire_autotrack_aos(win, 25544, "ISS", 4.0) is False
    assert win._pass_predictor.calls == 2
    assert win.fired == 0
    assert win._autotrack_aos_fired is False


def test_pass_reaching_min_el_fires() -> None:
    win = _fake_window(object())
    assert MainWindow._maybe_fire_autotrack_aos(win, 25544, "ISS", 3.0) is True
    assert win.fired == 1
    assert win._autotrack_aos_fired is True


def test_pass_not_found_yet_is_not_remembered() -> None:
    # A tick just before the computed AOS finds no pass at all: not a low pass.
    win = _fake_window(None, low=None)
    assert MainWindow._maybe_fire_autotrack_aos(win, 25544, "ISS", 0.0) is False
    assert win._autotrack_skipped_pass is None
    win._pass_predictor._current = object()
    assert MainWindow._maybe_fire_autotrack_aos(win, 25544, "ISS", 0.5) is True


def test_pass_is_looked_up_a_few_seconds_ahead() -> None:
    from datetime import UTC, datetime

    win = _fake_window(object())
    before = datetime.now(UTC)
    MainWindow._maybe_fire_autotrack_aos(win, 25544, "ISS", 0.0)
    assert (win._pass_predictor.times[0] - before).total_seconds() >= 4.0


def test_low_pass_cannot_take_over_and_is_not_predicted_every_tick() -> None:
    win = _fake_window(None, low=object())
    win._autotrack_rejected_candidates = {}
    assert MainWindow._autotrack_can_take_over(win, 47945) is False
    assert MainWindow._autotrack_can_take_over(win, 47945) is False
    assert win._pass_predictor.calls == 1
    # The verdict on the pass being tracked is untouched.
    assert win._autotrack_skipped_pass is None


def test_high_enough_pass_can_take_over() -> None:
    win = _fake_window(object())
    win._autotrack_rejected_candidates = {}
    assert MainWindow._autotrack_can_take_over(win, 25544) is True
