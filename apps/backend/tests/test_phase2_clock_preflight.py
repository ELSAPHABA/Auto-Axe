"""Deterministic relative-clock screening tests; never alter system clocks."""

import phase2_clock_preflight as probe
import pytest


def readings(mono_rate=1.0, utc_rate=1.0, utc_steps=None):
    utc_steps = utc_steps or {}
    return [
        probe.Reading(
            i * probe.NS,
            int(i * probe.NS * mono_rate),
            int(i * probe.NS * utc_rate) + utc_steps.get(i, 0),
        )
        for i in range(31)
    ]


def test_healthy_relative_clocks_do_not_claim_absolute_utc():
    report = probe.summarize(readings(), 30)
    assert report["status"] == "relative_clock_passed"
    assert report["absolute_utc_verified"] is False
    assert report["reference_seconds"] == 30


@pytest.mark.parametrize("rate", [0.930693, 1.07])
def test_rate_error_is_detected_even_if_utc_tracks_reference(rate):
    report = probe.summarize(readings(mono_rate=rate), 30)
    assert report["status"] == "relative_clock_failed"
    assert "monotonic_rate" in report["reasons"]


def test_wall_steps_cancel_at_end_but_are_detected():
    report = probe.summarize(readings(utc_steps={15: 2 * probe.NS}), 30)
    assert report["status"] == "relative_clock_failed"
    assert report["utc_rate_error_percent"] == 0
    assert "wall_step" in report["reasons"]
    assert "backward_clock" in report["reasons"]


def test_wall_rate_error():
    assert "utc_rate" in probe.summarize(readings(utc_rate=0.98), 30)["reasons"]


def test_windows_coarse_clock_is_tolerated():
    samples = readings()
    samples = [
        probe.Reading(
            r.reference_ns, r.monotonic_ns - (i % 2) * 15_625_000, r.utc_ns + (i % 2) * 15_625_000
        )
        for i, r in enumerate(samples)
    ]
    assert probe.summarize(samples, 30)["status"] == "relative_clock_passed"


def test_incomplete_samples_are_inconclusive():
    assert probe.summarize(readings()[:-1], 30)["reason"] == "sample_count"


def test_reference_stall_is_inconclusive():
    samples = readings()
    samples[1] = samples[0]
    assert probe.summarize(samples, 30)["reason"] == "reference_gap"


def test_large_gap_is_inconclusive():
    samples = readings()
    samples[-1] = probe.Reading(40 * probe.NS, 40 * probe.NS, 40 * probe.NS)
    assert probe.summarize(samples, 30)["reason"] == "reference_gap"


def test_slow_clock_read_is_inconclusive():
    samples = readings()
    samples[1] = probe.Reading(probe.NS, probe.NS, probe.NS, probe.MAX_READ_SPAN_NS + 1)
    assert probe.summarize(samples, 30)["reason"] == "read_span"


def test_windows_and_linux_use_distinct_references(monkeypatch):
    monkeypatch.setattr(probe.sys, "platform", "win32")
    assert probe.reference_clock() == ("windows_perf_counter", probe.time.perf_counter_ns)
    monkeypatch.setattr(probe.sys, "platform", "linux")
    monkeypatch.setattr(probe.time, "CLOCK_MONOTONIC_RAW", 4, raising=False)
    assert probe.reference_clock()[0] == "linux_monotonic_raw"
    monkeypatch.delattr(probe.time, "CLOCK_MONOTONIC_RAW")
    assert probe.reference_clock() == (None, None)
