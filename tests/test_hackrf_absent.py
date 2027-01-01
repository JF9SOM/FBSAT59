"""Opening a HackRF that is not attached must fail without trying to open it."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from sdr.device import SdrDevice, SdrDeviceInfo, _hackrf_absent


class _FakeDevice:
    found: tuple[dict[str, str], ...] = ()

    def __init__(self, _args: object) -> None:
        raise AssertionError("the device must not be opened")

    @classmethod
    def enumerate(cls, _query: str) -> tuple[dict[str, str], ...]:
        return cls.found


def test_absent_only_on_an_empty_answer() -> None:
    soapy = SimpleNamespace(Device=_FakeDevice)
    assert _hackrf_absent(soapy)
    assert not _hackrf_absent(SimpleNamespace(Device=SimpleNamespace(enumerate=lambda _q: ({},))))
    assert not _hackrf_absent(SimpleNamespace())  # enumerate unavailable


def test_open_returns_without_touching_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        pytest.skip("Windows opens the HackRF directly")
    monkeypatch.setitem(sys.modules, "SoapySDR", SimpleNamespace(Device=_FakeDevice))
    # CI has no SoapySDR installed; open() refuses early without it.
    monkeypatch.setattr("sdr.device.SOAPY_AVAILABLE", True)
    info = SdrDeviceInfo(
        driver="hackrf", label="x", serial="", hardware="", args={"driver": "hackrf"}
    )
    assert SdrDevice(info).open() is False
