"""Tests for HADES-SA CODEC2 voice reception (comms.voice, ui.digital_voice_tab)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from comms.voice import codec2
from comms.voice.hades_voice import (
    MASK,
    VoiceMessage,
    VoiceMessageAssembler,
    codec2_frames,
    parse_body,
    unmask,
)
from ui.digital_voice_tab import DigitalVoiceTab

FS = 250_000
BAUD = 800


def make_body(number: int, data: bytes | None = None) -> bytes:
    """The 38 bytes after the sync word of a voice packet (data is XOR-masked)."""
    plain = data if data is not None else bytes((number * 7 + i * 3) & 0xFF for i in range(35))
    return bytes([37, 0xB3, number]) + unmask(plain)


def test_mask_is_its_own_inverse() -> None:
    data = bytes(range(35))
    assert unmask(unmask(data)) == data
    assert len(MASK) == 35


def test_codec2_frames_are_28_bits_padded_to_4_bytes() -> None:
    frames = codec2_frames(bytes([0xFF] * 35))
    assert len(frames) == 10
    assert all(f == bytes([0xFF, 0xFF, 0xFF, 0xF0]) for f in frames)
    first = codec2_frames(bytes([0xAB, 0xCD, 0xEF, 0x12]) + bytes(31))
    assert first[0] == bytes([0xAB, 0xCD, 0xEF, 0x10])


def test_parse_body_accepts_only_voice_packets() -> None:
    body = make_body(5)
    packet = parse_body(body)
    assert packet is not None and packet.number == 5
    assert packet.data == bytes((5 * 7 + i * 3) & 0xFF for i in range(35))
    assert parse_body(bytes([37, 0xA3]) + body[2:]) is None  # SSDV type
    assert parse_body(bytes([36]) + body[1:]) is None  # wrong size
    assert parse_body(body[:20]) is None
    assert parse_body(bytes([37, 0xB3, 250]) + body[3:]) is None  # absurd number


def test_assembler_groups_packets_and_splits_messages() -> None:
    asm = VoiceMessageAssembler()
    for n in (0, 1, 3):
        msg, finished = asm.add(n, bytes(35), n * 0.4)
        assert finished is None
    assert msg.packet_count == 3 and msg.missing == [2]
    # the next slot, 10 s later, is a new message
    msg2, finished = asm.add(0, bytes(35), 14.0)
    assert finished is msg and finished.complete
    assert msg2 is not msg and msg2.packet_count == 1


def test_assembler_repairs_a_corrupted_packet_number_from_the_timing() -> None:
    asm = VoiceMessageAssembler()
    for n in range(8):
        number = 40 if n == 5 else n  # no CRC: one number has a bit error
        msg, _f = asm.add(number, bytes([n] * 35), 10.0 + n * 0.4)
    assert sorted(msg.packets) == list(range(8))
    assert msg.packets[5] == bytes([5] * 35)


def test_assembler_numbers_follow_the_arrival_times_across_losses() -> None:
    asm = VoiceMessageAssembler()
    for n in (4, 5, 8, 9):
        msg, _f = asm.add(n, bytes(35), 100.0 + n * 0.4)
    assert msg.missing == [0, 1, 2, 3, 6, 7]


def test_assembler_idle_closes_the_message() -> None:
    now = [0.0]
    asm = VoiceMessageAssembler(clock=lambda: now[0])
    msg, _f = asm.add(0, bytes(35))
    now[0] += 10.0
    assert asm.close_if_idle() is msg and msg.complete
    assert asm.close_if_idle() is None


def test_message_length_and_duration() -> None:
    m = VoiceMessage(0.0)
    m.packets = {2: bytes(35), 5: bytes(35)}
    assert m.length == 6
    assert m.missing == [0, 1, 3, 4]
    assert m.duration_s == pytest.approx(2.4)


@pytest.mark.skipif(not codec2.is_available(), reason="libcodec2 not installed")
def test_message_decodes_with_silence_for_missing_packets() -> None:
    m = VoiceMessage(0.0)
    m.packets = {1: bytes(35), 3: bytes(35)}
    pcm = m.to_pcm()
    assert pcm.dtype == np.int16
    assert len(pcm) == 4 * 3200
    assert not pcm[:3200].any() and not pcm[6400:9600].any()


def _fsk(
    bodies: list[bytes], snr_db: float = 20.0, baud: int = BAUD, shift: float = 1600.0
) -> np.ndarray:
    rng = np.random.default_rng(2)
    bits: list[int] = [1, 0] * 400
    for body in bodies:
        raw = b"\x55" * 4 + b"\xbf\x35" + body + b"\x55" * 2
        bits += [(b >> (7 - i)) & 1 for b in raw for i in range(8)]
    sym = np.array(bits)
    n = int(len(sym) * FS / baud)
    idx = (np.arange(n) * baud // FS).clip(max=len(sym) - 1)
    freq = np.where(sym[idx] == 1, -shift / 2, shift / 2) + 150.0
    sig = np.exp(2j * np.pi * np.cumsum(freq) / FS)
    sigma = 10 ** (-snr_db / 20) / np.sqrt(2)
    noise = sigma * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return (sig + noise).astype(np.complex64)


def test_stream_decodes_voice_packets_from_iq() -> None:
    pytest.importorskip("scipy")
    from comms.voice.hades_voice import FskVoiceStream

    bodies = [make_body(n) for n in range(6)]
    iq = np.concatenate([_fsk(bodies), np.zeros(8 * FS, dtype=np.complex64)])
    stream = FskVoiceStream(FS)
    got = []
    for a in range(0, len(iq), FS // 4):
        got.extend(stream.feed(iq[a : a + FS // 4]))
    assert {p.number for p in got} == set(range(6))
    for p in got:
        assert p.data == bytes((p.number * 7 + i * 3) & 0xFF for i in range(35))


def test_stream_decodes_the_200_bps_downlink() -> None:
    pytest.importorskip("scipy")
    from comms.voice.hades_voice import SLOW_PACKET_SECONDS, FskVoiceStream

    bodies = [make_body(n) for n in range(5)]
    iq = np.concatenate(
        [_fsk(bodies, baud=200, shift=1170.0), np.zeros(10 * FS, dtype=np.complex64)]
    )
    stream = FskVoiceStream(FS)
    got = []
    for a in range(0, len(iq), FS // 4):
        got.extend(stream.feed(iq[a : a + FS // 4]))
    assert {p.number for p in got} == set(range(5))
    assert all(p.interval_s == SLOW_PACKET_SECONDS for p in got)


def test_assembler_numbers_packets_of_the_slow_downlink_by_their_spacing() -> None:
    asm = VoiceMessageAssembler()
    for n in (0, 1, 2, 4):
        number = 33 if n == 2 else n  # one number has a bit error
        msg, finished = asm.add(number, bytes([n] * 35), 5.0 + n * 1.6, interval_s=1.6)
        assert finished is None
    assert sorted(msg.packets) == [0, 1, 2, 4]
    assert msg.packets[2] == bytes([2] * 35)


class _FakeRadioControl(QWidget):
    rig_connected = Signal()
    rig_disconnected = Signal()
    rig2_connected = Signal()
    rig2_disconnected = Signal()
    sdr_connected = Signal()
    sdr_disconnected = Signal()
    transmitter_changed = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._rig1: Any = None
        self._rig2: Any = None


class _Pipeline:
    class _Device:
        sample_rate = 250_000

    _device = _Device()

    def __init__(self) -> None:
        self.subscribers: list[Any] = []

    def subscribe(self, cb: Any) -> None:
        self.subscribers.append(cb)

    def unsubscribe(self, cb: Any) -> None:
        self.subscribers.remove(cb)


class _Rig:
    is_sdr = True

    def __init__(self, pipeline: _Pipeline) -> None:
        self._pipeline = pipeline


@pytest.fixture
def rc(qtbot: QtBot) -> _FakeRadioControl:
    w = _FakeRadioControl()
    qtbot.addWidget(w)
    return w


@pytest.fixture
def tab(qtbot: QtBot, rc: _FakeRadioControl) -> DigitalVoiceTab:
    t = DigitalVoiceTab(sqlite3.connect(":memory:"), rc)
    t._auto_save_cb.setChecked(False)
    qtbot.addWidget(t)
    return t


def test_tab_without_an_sdr_says_so(tab: DigitalVoiceTab) -> None:
    assert "SDR" in tab._source_label.text()
    assert tab._demod is None


def test_tab_subscribes_to_the_sdr_and_unsubscribes(
    tab: DigitalVoiceTab, rc: _FakeRadioControl
) -> None:
    pipeline = _Pipeline()
    rc._rig1 = _Rig(pipeline)
    rc.sdr_connected.emit()
    demod = tab._demod
    assert demod is not None and len(pipeline.subscribers) == 1
    rc.sdr_disconnected.emit()
    assert tab._demod is None and pipeline.subscribers == []


def test_tab_lists_messages_as_packets_arrive(tab: DigitalVoiceTab) -> None:
    tab._on_packet(0, bytes(35), 0.0)
    tab._on_packet(1, bytes(35), 0.4)
    tab._on_packet(3, bytes(35), 1.2)
    assert tab._list.count() == 1
    text = tab._list.item(0).text()
    assert "3/4 packets" in text and "1.6 s" in text
    tab._on_packet(0, bytes(35), 20.0)  # the next slot: a second message
    assert tab._list.count() == 2
    assert tab._save_btn.isEnabled()


def test_idle_tick_completes_the_message(tab: DigitalVoiceTab) -> None:
    tab._on_packet(0, bytes(35), 0.0)
    tab._assembler.current.last_at -= 10.0  # type: ignore[union-attr]
    tab._on_idle_tick()
    assert "receiving" not in tab._list.item(0).text()


def test_tab_has_a_mode_box_with_the_2fsk_modes(tab: DigitalVoiceTab) -> None:
    assert [tab._mode_combo.itemText(i) for i in range(tab._mode_combo.count())] == [
        "HADES-SA 2FSK 800/200bps",
        "UNNE-1B 2FSK 200bps",
    ]


def test_tab_shows_raw_packets_as_sent(tab: DigitalVoiceTab) -> None:
    tab._on_packet(7, bytes(35), 2.8)
    line = tab._raw_edit.toPlainText()
    assert "#07" in line and "25 B3 07" in line
    assert tab._view_tabs.tabText(0) == "Raw Packets"
    assert tab._view_tabs.tabText(1) == "Speech-to-Text"
    assert "1" in tab._raw_count_label.text()


def test_recognition_result_follows_the_selected_message(tab: DigitalVoiceTab) -> None:
    tab._on_packet(0, bytes(35), 0.0)
    item = tab._list.item(0)
    item.recognized = ("es", "En un lugar de la Mancha")  # type: ignore[union-attr]
    tab._on_selection_changed()
    assert tab._text_edit.toPlainText() == "En un lugar de la Mancha"
    assert "es" in tab._language_label.text()


def test_voice_matcher_picks_the_hades_sa_800_bps_downlink() -> None:
    from comms.mode_detection import COMMS_TAB_CONFIG, is_digital_voice_transmitter

    hades = {"norad_cat_id": 68446, "mode": "GENESIS FSK", "baud": 800}
    assert is_digital_voice_transmitter(hades)
    assert is_digital_voice_transmitter({**hades, "baud": 200})
    assert not is_digital_voice_transmitter({**hades, "baud": 1200})
    assert not is_digital_voice_transmitter({**hades, "norad_cat_id": 25544})
    assert not is_digital_voice_transmitter({**hades, "mode": "SSDV"})
    assert COMMS_TAB_CONFIG["voice"].show_input_source


def test_whisper_audio_is_resampled_to_16k_float() -> None:
    from comms.voice.recognize import to_whisper_audio

    out = to_whisper_audio(np.array([0, 16384, -16384, 32767], dtype=np.int16))
    assert out.dtype == np.float32 and len(out) == 8
    assert out[2] == pytest.approx(0.5)


# ---- CRC-checked packets from another tab (UNNE-1B voice via the Telemetry tab) ----------- #


def test_trusted_message_keeps_its_numbers_at_any_spacing() -> None:
    """UNNE-1B sends a packet every 1.5 s, not every 0.4 s: no timing repair for them."""
    a = VoiceMessageAssembler()
    for n in range(6):
        a.add(n, bytes([n]) * 35, 1.5 * n, trusted=True)
    assert a.current is not None
    assert sorted(a.current.packets) == [0, 1, 2, 3, 4, 5]
    assert a.current.packets[3] == bytes([3]) * 35
    # the same packets without trust are renumbered from the timing (0.4 s per packet)
    b = VoiceMessageAssembler()
    for n in range(6):
        b.add(n, bytes([n]) * 35, 1.5 * n)
    assert b.current is not None
    assert sorted(b.current.packets) != [0, 1, 2, 3, 4, 5]


def test_trusted_message_fills_gaps_from_the_next_cycle() -> None:
    """The satellite repeats the 37 packets; the first copy of each number is kept."""
    a = VoiceMessageAssembler()
    a.add(0, b"A" * 35, 0.0, trusted=True)
    a.add(2, b"C" * 35, 3.0, trusted=True)  # packet 1 lost
    a.add(1, b"B" * 35, 4.5, trusted=True)  # ...and heard in the next cycle
    a.add(2, b"X" * 35, 6.0, trusted=True)  # a repeat does not replace the first copy
    m = a.current
    assert m is not None
    assert m.packets == {0: b"A" * 35, 1: b"B" * 35, 2: b"C" * 35}
    assert m.missing == []


def test_trusted_and_untrusted_packets_never_share_a_message() -> None:
    a = VoiceMessageAssembler()
    a.add(0, bytes(35), 0.0)
    _msg, finished = a.add(0, bytes(35), 1.0, trusted=True)
    assert finished is not None and not finished.trusted
    assert a.current is not None and a.current.trusted


def test_tab_takes_a_trusted_packet_from_outside(tab: DigitalVoiceTab) -> None:
    for n in (0, 1, 2, 4):
        tab.add_external_packet(n, bytes(35), 1.5 * n)
    assert tab._list.count() == 1
    text = tab._list.item(0).text()
    assert "4/5 packets" in text  # numbers 0..4, one missing
    assert " fc " in tab._raw_edit.toPlainText().lower()  # logged with UNNE-1's type/address


def test_main_window_opens_the_voice_tab_behind_and_forwards_packets(
    qtbot: QtBot, rc: _FakeRadioControl
) -> None:
    """MainWindow's slots for the Telemetry tab's voice signals (host stubbed, no full window)."""
    from PySide6.QtWidgets import QTabWidget

    from ui.main_window import MainWindow

    tabs = QTabWidget()
    qtbot.addWidget(tabs)
    tabs.addTab(QWidget(), "Telemetry")
    host: Any = QWidget()  # the tab's parent must be a real widget
    qtbot.addWidget(host)
    host._tab_widget = tabs
    host._conn = sqlite3.connect(":memory:")
    host._radio_control = rc
    host._comms_tab_keys = {}
    host._add_tab_close_button = lambda tab: None
    host._notify_comms_tab_of_rig_state = lambda tab: None
    host._find_comms_tab = lambda key: MainWindow._find_comms_tab(host, key)  # type: ignore[arg-type]
    host._open_digital_voice_tab = lambda activate: MainWindow._open_digital_voice_tab(  # type: ignore[arg-type]
        host, activate
    )
    MainWindow._on_telemetry_voice_packet(host, 0, bytes(35), 0.0)  # type: ignore[arg-type]
    assert tabs.count() == 1  # no tab yet: the packet is dropped, nothing opens by itself
    MainWindow._on_telemetry_voice_tab_requested(host)  # type: ignore[arg-type]
    assert tabs.count() == 2 and tabs.currentIndex() == 0  # opened behind the current tab
    voice = tabs.widget(1)
    assert isinstance(voice, DigitalVoiceTab)
    voice._auto_save_cb.setChecked(False)
    MainWindow._on_telemetry_voice_tab_requested(host)  # type: ignore[arg-type]
    assert tabs.count() == 2  # asking again does not open a second one
    MainWindow._on_telemetry_voice_packet(host, 3, bytes(35), 4.5)  # type: ignore[arg-type]
    assert voice._list.count() == 1 and "1/4 packets" in voice._list.item(0).text()
    MainWindow._on_open_digital_voice(host)  # type: ignore[arg-type]
    assert tabs.currentIndex() == 1  # the menu entry still brings it to the front


def test_file_decoder_decodes_a_recording_for_both_downlinks(tmp_path: Any) -> None:
    pytest.importorskip("scipy")
    from comms.voice.hades_voice import FskVoiceFileDecoder
    from tests.test_iq_wav_fast_decode import _write_wav

    for baud, shift, interval in ((800, 1600.0, 0.4), (200, 1170.0, 1.6)):
        path = tmp_path / f"rec{baud}.iq.wav"
        iq = np.concatenate(
            [_fsk([make_body(n) for n in range(4)], baud=baud, shift=shift), _silence()]
        )
        _write_wav(path, iq, rate=FS)
        job = FskVoiceFileDecoder(path)
        got: list[tuple[int, float]] = []
        done: list[int] = []
        job.packet_found.connect(lambda n, _d, _t, i, got=got: got.append((n, i)))
        job.decoded.connect(lambda _dur, _el, n, done=done: done.append(n))
        job.run()  # in this thread: no event loop needed for direct connections
        assert sorted(n for n, _i in got) == [0, 1, 2, 3]
        assert {i for _n, i in got} == {interval}
        assert done == [4]


def _silence() -> np.ndarray:
    return np.zeros(8 * FS, dtype=np.complex64)


def test_file_decoder_reports_an_unreadable_file(tmp_path: Any) -> None:
    from comms.voice.hades_voice import FskVoiceFileDecoder

    bad = tmp_path / "x.wav"
    bad.write_bytes(b"not a wav")
    job = FskVoiceFileDecoder(bad)
    errors: list[str] = []
    job.failed.connect(errors.append)
    job.run()
    assert errors


def test_assembler_close_current_ends_the_message() -> None:
    asm = VoiceMessageAssembler()
    msg, _f = asm.add(0, bytes(35), 0.0)
    assert asm.close_current() is msg and msg.complete
    assert asm.current is None and asm.close_current() is None


def test_tab_fast_decode_fills_the_list(tab: DigitalVoiceTab, tmp_path: Any, qtbot: QtBot) -> None:
    pytest.importorskip("scipy")
    from tests.test_iq_wav_fast_decode import _write_wav

    path = tmp_path / "rec.iq.wav"
    iq = np.concatenate(
        [_fsk([make_body(n) for n in range(5)], baud=200, shift=1170.0), _silence()]
    )
    _write_wav(path, iq, rate=FS)
    tab._combo_decode_speed.setCurrentIndex(tab._combo_decode_speed.findData("fast"))
    tab._start_fast_decode(path)
    qtbot.waitUntil(lambda: tab._fast_job is None, timeout=60_000)
    assert tab._list.count() == 1
    assert "5/5 packets" in tab._list.item(0).text()
    assert tab._decode_iq_btn.isEnabled()
    assert "Decoded" in tab._status.text()


def test_tab_fast_decode_leaves_recognize_enabled(
    tab: DigitalVoiceTab, tmp_path: Any, qtbot: QtBot
) -> None:
    pytest.importorskip("scipy")
    from tests.test_iq_wav_fast_decode import _write_wav

    path = tmp_path / "rec.iq.wav"
    iq = np.concatenate(
        [_fsk([make_body(n) for n in range(5)], baud=200, shift=1170.0), _silence()]
    )
    _write_wav(path, iq, rate=FS)
    tab._start_fast_decode(path)
    qtbot.waitUntil(lambda: tab._fast_job is None, timeout=60_000)
    assert tab._list.currentItem() is not None
    assert tab._recognize_btn.isEnabled()


def test_translate_parses_the_service_reply_and_splits_long_text() -> None:
    from comms.voice import translate

    reply = {
        "responseStatus": 200,
        "responseData": {"translatedText": "こんにちは", "detectedLanguage": "es"},
    }
    assert translate.parse_response(reply) == ("es", "こんにちは")
    pieces = translate.chunks("One. Two. Three. " * 200, limit=100)
    assert all(len(p) <= 100 for p in pieces) and len(pieces) > 1
    assert " ".join(pieces).count("Three.") == 200
    assert translate.chunks("x" * 250, limit=100) == ["x" * 100, "x" * 100, "x" * 50]
    assert all(len(p) <= 450 for p in translate.chunks("palabra " * 300))


def test_translate_reports_quota_and_service_errors() -> None:
    from comms.voice import translate

    quota = {
        "responseStatus": 200,
        "responseData": {
            "translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS"
        },
    }
    with pytest.raises(translate.RateLimitedError):
        translate.parse_response(quota)
    too_long = {
        "responseStatus": 403,
        "responseData": {"translatedText": "QUERY LENGTH LIMIT EXCEEDED"},
    }
    with pytest.raises(ValueError, match="QUERY LENGTH"):
        translate.parse_response(too_long)


def _recognized_item(tab: DigitalVoiceTab) -> Any:
    tab._on_packet(0, bytes(35), 0.0)
    item = tab._current_item()
    assert item is not None
    item.recognized = ("es", "Hola mundo")
    tab._on_selection_changed()
    return item


def test_translate_button_translates_into_the_chosen_language(
    tab: DigitalVoiceTab, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from comms.voice import translate

    calls: list[tuple[str, str]] = []

    def fake(text: str, target: str, source: str = "auto", timeout: float = 15.0) -> Any:
        calls.append((text, target))
        return "es", f"[{target}] {text}"

    monkeypatch.setattr(translate, "translate", fake)
    item = _recognized_item(tab)
    tab._translate_combo.setCurrentIndex(tab._translate_combo.findData("en"))
    assert tab._translate_btn.isEnabled()
    tab._translate_btn.click()
    qtbot.waitUntil(lambda: tab._translate_worker is None, timeout=10_000)
    assert calls == [("Hola mundo", "en")]
    assert item.translations == {"en": "[en] Hola mundo"}
    assert tab._translation_edit.toPlainText() == "[en] Hola mundo"
    # another language has no translation yet
    tab._translate_combo.setCurrentIndex(tab._translate_combo.findData("ja"))
    assert tab._translation_edit.toPlainText() == ""


def test_auto_translate_runs_after_recognition(
    tab: DigitalVoiceTab, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from comms.voice import translate

    monkeypatch.setattr(translate, "translate", lambda text, target, **_k: ("es", "Hello world"))
    item = _recognized_item(tab)
    tab._translate_combo.setCurrentIndex(tab._translate_combo.findData("en"))
    tab._auto_translate_cb.setChecked(True)
    qtbot.waitUntil(
        lambda: tab._translate_worker is None and bool(item.translations), timeout=10_000
    )
    assert tab._translation_edit.toPlainText() == "Hello world"


def test_text_already_in_the_target_language_is_not_sent(
    tab: DigitalVoiceTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    from comms.voice import translate

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("must not be called")

    monkeypatch.setattr(translate, "translate", boom)
    item = _recognized_item(tab)
    tab._translate_combo.setCurrentIndex(tab._translate_combo.findData("es"))
    tab._translate_btn.click()
    assert item.translations == {"es": "Hola mundo"}


def test_translation_failure_keeps_the_recognised_text(
    tab: DigitalVoiceTab, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from comms.voice import translate

    def fail(*_a: Any, **_k: Any) -> Any:
        raise OSError("offline")

    monkeypatch.setattr(translate, "translate", fail)
    item = _recognized_item(tab)
    tab._translate_combo.setCurrentIndex(tab._translate_combo.findData("ja"))
    tab._translate_btn.click()
    qtbot.waitUntil(lambda: tab._translate_worker is None, timeout=10_000)
    assert "offline" in tab._status.text()
    assert item.recognized == ("es", "Hola mundo") and item.translations == {}
    assert tab._text_edit.toPlainText() == "Hola mundo"


def _service_client(handler: Any) -> Any:
    import httpx

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_translate_sends_one_request_per_chunk_with_autodetect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from comms.voice import translate

    seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "responseStatus": 200,
                "responseData": {"translatedText": "ok", "detectedLanguage": "es"},
            },
        )

    real = httpx.Client
    monkeypatch.setattr(
        translate.httpx, "Client", lambda **_k: real(transport=httpx.MockTransport(handler))
    )
    assert translate.translate("Uno. " * 300, "ja") == ("es", " ".join(["ok"] * len(seen)))
    assert len(seen) > 1
    assert all(p["langpair"] == "Autodetect|ja" and len(p["q"]) <= 450 for p in seen)


def test_translate_maps_http_429_to_rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from comms.voice import translate

    real = httpx.Client
    monkeypatch.setattr(
        translate.httpx,
        "Client",
        lambda **_k: real(transport=httpx.MockTransport(lambda _r: httpx.Response(429))),
    )
    with pytest.raises(translate.RateLimitedError):
        translate.translate("Hola", "ja")


def test_tab_shows_a_rate_limit_message(
    tab: DigitalVoiceTab, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from comms.voice import translate

    def limited(*_a: Any, **_k: Any) -> Any:
        raise translate.RateLimitedError("x")

    monkeypatch.setattr(translate, "translate", limited)
    _recognized_item(tab)
    tab._translate_combo.setCurrentIndex(tab._translate_combo.findData("ja"))
    tab._translate_btn.click()
    qtbot.waitUntil(lambda: tab._translate_worker is None, timeout=10_000)
    assert "limit is reached" in tab._status.text() and "429" not in tab._status.text()


def _write_audio(path: Any, rate: int, seconds: float = 1.0, channels: int = 1) -> None:
    import soundfile as sf

    t = np.arange(int(rate * seconds)) / rate
    tone = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    data = np.tile(tone[:, None], (1, channels)) if channels > 1 else tone
    sf.write(str(path), data, rate)


@pytest.mark.parametrize(("rate", "channels"), [(8000, 1), (16000, 1), (44100, 2)])
def test_audio_file_is_loaded_as_8k_mono_int16(tmp_path: Any, rate: int, channels: int) -> None:
    pytest.importorskip("soundfile")
    from comms.voice.audio_file import load_audio_file

    path = tmp_path / "a.wav"
    _write_audio(path, rate, channels=channels)
    pcm = load_audio_file(path)
    assert pcm.dtype == np.int16 and pcm.ndim == 1
    assert abs(len(pcm) - 8000) <= 2
    assert 12000 < int(np.abs(pcm).max()) < 17000  # 0.5 of full scale, kept after resampling


def test_audio_file_resampling_works_without_scipy(monkeypatch: pytest.MonkeyPatch) -> None:
    from comms.voice import audio_file

    monkeypatch.setattr(audio_file, "_SCIPY_AVAILABLE", False)
    x = np.sin(2 * np.pi * 300 * np.arange(44100) / 44100).astype(np.float32)
    out = audio_file.resample(x, 44100)
    assert abs(len(out) - 8000) <= 2 and 0.8 < float(np.abs(out).max()) <= 1.01


def test_unreadable_audio_file_is_reported(tab: DigitalVoiceTab, tmp_path: Any) -> None:
    pytest.importorskip("soundfile")
    bad = tmp_path / "x.wav"
    bad.write_bytes(b"not audio")
    assert not tab.add_audio_file(bad)
    assert "Could not read" in tab._status.text() and tab._list.count() == 0


def test_audio_file_becomes_a_message_that_can_be_recognised(
    tab: DigitalVoiceTab, tmp_path: Any, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("soundfile")
    from comms.voice import recognize

    seen: list[tuple[int, str]] = []

    def fake(pcm: np.ndarray, language: str | None = None) -> tuple[str, str]:
        seen.append((len(pcm), str(pcm.dtype)))
        return "es", "Hola mundo"

    monkeypatch.setattr(recognize, "transcribe", fake)
    monkeypatch.setattr(recognize, "is_available", lambda: True)
    path = tmp_path / "msg.wav"
    _write_audio(path, 16000, seconds=2.0)
    assert tab.add_audio_file(path)
    assert tab._list.count() == 1 and "msg.wav" in tab._list.item(0).text()
    assert tab._recognize_btn.isEnabled() and not tab._save_btn.isEnabled()
    tab._recognize_btn.click()
    qtbot.waitUntil(lambda: tab._worker is None, timeout=10_000)
    assert seen and abs(seen[0][0] - 16000) <= 2 and seen[0][1] == "int16"
    assert tab._text_edit.toPlainText() == "Hola mundo"


def test_recognition_language_can_be_fixed(
    tab: DigitalVoiceTab, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from comms.voice import recognize

    used: list[str | None] = []

    def fake(pcm: np.ndarray, language: str | None = None) -> tuple[str, str]:
        used.append(language)
        return language or "gl", "texto"

    monkeypatch.setattr(recognize, "transcribe", fake)
    monkeypatch.setattr(recognize, "is_available", lambda: True)
    monkeypatch.setattr(codec2, "is_available", lambda: True)
    # The CODEC2 decode needs libcodec2, which CI does not have: hand over silence instead.
    monkeypatch.setattr(tab, "_decoded_pcm", lambda message: np.zeros(8000, dtype=np.int16))
    tab._on_packet(0, bytes(35), 0.0)
    for choice in ("auto", "es"):
        tab._recognize_language_combo.setCurrentIndex(
            tab._recognize_language_combo.findData(choice)
        )
        tab._recognize_btn.click()
        qtbot.waitUntil(lambda: tab._worker is None, timeout=10_000)
    assert used == [None, "es"]
    assert tab._language_label.text().endswith("es")


def test_tab_uploads_received_packets_to_satnogs(
    tab: DigitalVoiceTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ui.digital_voice_tab as mod

    conn = tab._conn
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT, updated_at DATETIME)"
    )
    conn.executemany(
        "INSERT INTO app_settings (key, value) VALUES (?, ?)",
        [
            ("callsign", "N0CALL"),
            ("observer_location", '{"latitude_deg": 35.0, "longitude_deg": 139.0}'),
            ("satnogs_upload_settings", '{"enabled": false, "api_key": "k"}'),
        ],
    )
    sent: list[tuple[bytes, int]] = []

    class _Uploader:
        def submit(
            self, conn: Any, raw: bytes, norad: int, when: Any, on_result: Any = None
        ) -> bool:
            sent.append((raw, norad))
            return True

    monkeypatch.setattr(mod, "get_satnogs_uploader", lambda: _Uploader())
    button = tab._btn_satnogs_toggle
    row = next(
        lay
        for lay in (tab.layout().itemAt(i).layout() for i in range(tab.layout().count()))
        if lay is not None and lay.indexOf(tab._decode_iq_btn) >= 0
    )
    assert row.indexOf(button) == row.indexOf(tab._decode_iq_btn) - 1

    data = bytes(range(35))
    tab._on_demod_packet(1, data, 0.0, 0.4)  # the switch is off
    assert sent == []

    button.click()
    assert button.text().endswith("ON")
    tab._on_demod_packet(2, data, 0.4, 0.4)
    tab._on_demod_packet(2, data, 0.4, 0.4)  # the same packet again
    tab.add_external_packet(3, data, 0.8)  # the Telemetry tab uploads its own frames
    assert sent == [(bytes([0xB3, 2]) + unmask(data), 68446)]


def test_csv_import_groups_merges_and_adds_messages(
    tab: DigitalVoiceTab, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QMessageBox

    from comms.voice.csv_import import extract_voice_from_csv

    def line(when: str, data: bytes, number: int, observer: str, header: int = 0xB3) -> str:
        return f"{when}|{(bytes([header, number]) + unmask(data)).hex().upper()}||{observer}"

    first, other = bytes(range(35)), bytes(range(100, 135))
    damaged = bytes([first[0] ^ 0xFF]) + first[1:]
    lines = [line("2026-12-11 10:00:01", damaged, 0, "A")]
    # Two receptions a day apart, each with packets missing, make one complete message
    lines += [line("2026-12-11 10:00:02", first, n, "B") for n in (0, 1, 2, 3)]
    lines += [line("2026-12-12 10:00:00", first, n, "C") for n in (0, 2, 3, 4, 5)]
    # Another message, with packet 3 never received: left out
    lines += [line("2026-12-11 10:00:20", other, n, "B") for n in (0, 1, 2, 4)]
    lines += [line("2026-12-11 11:00:00", other, 7, "B")]  # a lone fragment
    lines += ["2026-12-11 11:00:00|A31122||B"]  # not a voice packet
    path = tmp_path / "frames.csv"
    path.write_text("\n".join(lines))

    found = extract_voice_from_csv(path)
    assert (found.frames, found.voice_frames, found.incomplete) == (16, 15, 1)
    assert len(found.messages) == 1
    assert found.messages[0].packets == {n: first for n in range(6)}

    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    tab.import_csv(path)
    tab.import_csv(path)  # the same file again adds nothing
    assert tab._list.count() == 1
    assert tab._list.item(0).text().startswith("2026-12-11 10:00:01 UTC")
    assert tab._list.item(0).message.packets[0] == first
    assert tab._list.item(0).message.missing == []


def test_parse_body_header_selects_unne1b_packets() -> None:
    body = bytes([37, 0xFC, 3]) + make_body(3)[3:]
    assert parse_body(body) is None  # not type 11
    packet = parse_body(body, header=0xFC)
    assert packet is not None and packet.number == 3
    assert parse_body(make_body(3), header=0xFC) is None  # a HADES-SA packet


def test_unne1b_profile_decodes_the_wide_200_bps_downlink() -> None:
    pytest.importorskip("scipy")
    from comms.voice.hades_voice import (
        PROFILE_HADES_SA,
        PROFILE_UNNE1B,
        SLOW_PACKET_SECONDS,
        FskVoiceStream,
    )

    bodies = [bytes([37, 0xFC, n]) + make_body(n)[3:] for n in range(5)]
    iq = np.concatenate(
        [_fsk(bodies, baud=200, shift=1700.0), np.zeros(10 * FS, dtype=np.complex64)]
    )

    def run(profile: str) -> list[Any]:
        stream = FskVoiceStream(FS, profile)
        got: list[Any] = []
        for a in range(0, len(iq), FS // 4):
            got.extend(stream.feed(iq[a : a + FS // 4]))
        return got

    got = run(PROFILE_UNNE1B)
    assert {p.number for p in got} == set(range(5))
    assert all(p.interval_s == SLOW_PACKET_SECONDS for p in got)
    assert run(PROFILE_HADES_SA) == []
