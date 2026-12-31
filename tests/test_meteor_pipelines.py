"""Tests for the METEOR / HRPT tab pipeline table."""

from comms.meteor.satdump import METEOR_NORAD_IDS, METEOR_PIPELINES


def test_gk2a_lrit_pipeline_defined() -> None:
    """GK-2A LRIT uses SatDump's gk2a_lrit pipeline at 1692.14 MHz."""
    entries = [p for p in METEOR_PIPELINES if p["pipeline"] == "gk2a_lrit"]
    assert len(entries) == 1
    p = entries[0]
    assert p["norad"] == 43823
    assert p["frequency"] == 1_692_140_000
    assert p["samplerate"] == 1_000_000


def test_gk2a_hrit_pipeline_defined() -> None:
    """GK-2A HRIT uses SatDump's gk2a_hrit pipeline at 1695.4 MHz, 6 Msps."""
    entries = [p for p in METEOR_PIPELINES if p["pipeline"] == "gk2a_hrit"]
    assert len(entries) == 1
    p = entries[0]
    assert p["norad"] == 43823
    assert p["frequency"] == 1_695_400_000
    assert p["samplerate"] == 6_000_000


def test_all_pipeline_norads_are_known() -> None:
    """Every pipeline's NORAD ID must be in METEOR_NORAD_IDS."""
    for p in METEOR_PIPELINES:
        assert int(p["norad"]) in METEOR_NORAD_IDS
