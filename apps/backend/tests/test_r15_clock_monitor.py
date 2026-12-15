"""Clock guard tests use injected readings, never change the system clock."""

import asyncio
import json
import threading

import pytest
import r15_clock_monitor as guard_module
from phase2_clock_preflight import NS, Reading
from r15_clock_monitor import ArmClockEvidence, ArmClockGuard, ClockIntegrityError, run_monitored
from r15_linux_pool_benchmark import verify_balanced_clock_output


def reading(seconds, *, rate=1.0, step=0, span=0):
    return Reading(
        int(seconds * NS), int(seconds * NS * rate), int((seconds * rate + step) * NS), span
    )


def test_healthy_full_workload():
    guard = ArmClockEvidence("fixture")
    guard.observe(reading(0))
    guard.begin_workload()
    for second in range(1, 61):
        guard.observe(reading(second))
    guard.end_workload()
    report = guard.report(True)
    assert report["status"] == "relative_clock_passed"
    assert report["absolute_utc_verified"] is False
    assert report["rate_windows"] == 1
    assert report["workload"]["reference_seconds"] == 60
    assert report["checks"] == 61


@pytest.mark.parametrize(
    ("samples", "reason"),
    [
        ([reading(0), reading(0.1, step=-0.5)], "backward_clock"),
        ([reading(0), reading(1, step=0.5)], "wall_step"),
        ([reading(0), reading(6)], "sample_gap"),
        ([reading(0), reading(1, span=NS)], "read_span"),
        ([reading(0), reading(0)], "reference_gap"),
        ([reading(s, rate=1.015) for s in range(61)], "monotonic_rate"),
    ],
)
def test_first_failure_latched(samples, reason):
    guard = ArmClockEvidence("fixture")
    for sample in samples:
        guard.observe(sample)
    failure = guard.report(False)["failure"]
    assert failure["reason"] == reason
    assert failure["reading"] is not None
    guard.observe(reading(100))
    assert guard.report(True)["failure"] == failure


def test_short_raw_workload_fails_without_full_rate_window():
    guard = ArmClockEvidence("fixture")
    guard.observe(reading(0))
    guard.begin_workload()
    for s in range(1, 60):
        guard.observe(reading(s, rate=1.017))
    guard.end_workload()
    assert guard.rate_windows == 0
    assert guard.report(True)["failure"]["reason"] == "short_workload_reference"


def test_boundary_detects_bad_rate_before_next_monitor_window():
    guard = ArmClockEvidence("fixture")
    # First full window is healthy; workload starts slightly after its anchor.
    for s in range(61):
        guard.observe(reading(s))
    guard.observe(reading(61))
    guard.begin_workload()
    # A full-window sample is still healthy enough, but this later workload
    # boundary captures a rate discontinuity from the remaining interval.
    for s in range(62, 121):
        guard.observe(reading(s))
    # Explicit workload boundary with 60s RAW but 60.4s mono and UTC.
    guard.observe(Reading(121 * NS, 121 * NS + 400_000_000, 121 * NS + 400_000_000))
    guard.end_workload()
    assert guard.report(True)["failure"]["reason"] == "workload_rate"


def test_missing_workload_never_passes():
    guard = ArmClockEvidence("fixture")
    guard.observe(reading(0))
    assert guard.report(True)["failure"]["reason"] == "missing_workload_boundary"


@pytest.mark.asyncio
async def test_watchdog_interrupts_and_cleanup_runs(monkeypatch):
    monkeypatch.setattr(guard_module, "INTERVAL", 0.001)
    inject = threading.Event()
    counter = 0

    def reader(_):
        nonlocal counter
        counter += 1
        return reading(counter * 0.01, step=-0.5 if inject.is_set() else 0)

    faults, reports, cleaned = [], [], []
    guard = ArmClockGuard("fixture", lambda: 0, reader=reader, on_failure=faults.append)

    async def operation(_):
        try:
            inject.set()
            await asyncio.sleep(10)
        finally:
            cleaned.append(True)

    with pytest.raises(ExceptionGroup) as raised:
        async with asyncio.timeout(2):
            await run_monitored(operation, reports.append, guard=guard)
    assert any(isinstance(exc, ClockIntegrityError) for exc in raised.value.exceptions)
    assert cleaned == [True] and len(faults) == len(reports) == 1
    assert reports[0]["failure"] == faults[0]
    assert reports[0]["failure"]["reason"] == "backward_clock"
    assert not guard.thread.is_alive()


@pytest.mark.asyncio
async def test_reader_exception_is_not_a_pass():
    def reader(_):
        raise OSError("synthetic secret text")

    reports = []
    guard = ArmClockGuard("fixture", lambda: 0, reader=reader)

    async def never_run(_):
        pytest.fail("invalid clock started workload")

    with pytest.raises(ClockIntegrityError):
        await run_monitored(never_run, reports.append, guard=guard)
    assert reports[0]["failure"]["reason"] == "clock_read_failed"
    assert "secret" not in json.dumps(reports)


@pytest.mark.asyncio
async def test_blocked_reader_does_not_block_event_loop(monkeypatch):
    monkeypatch.setattr(guard_module, "BOUNDARY_TIMEOUT", 0.05)
    release = threading.Event()
    reports = []

    def reader(_):
        release.wait(5)
        return reading(0)

    guard = ArmClockGuard("fixture", lambda: 0, reader=reader)

    async def never_run(_):
        pytest.fail("stuck clock started workload")

    try:
        with pytest.raises(ClockIntegrityError):
            async with asyncio.timeout(1):
                await run_monitored(never_run, reports.append, guard=guard)
        assert reports[0]["failure"]["reason"] == "boundary_timeout"
        assert reports[0]["status"] == "inconclusive"
    finally:
        release.set()
        guard.thread.join(timeout=1)
    assert not guard.thread.is_alive()


@pytest.mark.asyncio
async def test_worker_error_preserved_as_incomplete():
    reports = []

    async def operation(_):
        raise ValueError("fixture error")

    with pytest.raises(ExceptionGroup) as raised:
        await run_monitored(operation, reports.append)
    assert any(isinstance(exc, ValueError) for exc in raised.value.exceptions)
    assert reports[0]["status"] == "incomplete"


def output(clock=None, result=None, fault=False):
    clock = clock or {
        "arm": "direct",
        "index": 1,
        "status": "relative_clock_passed",
        "absolute_utc_verified": False,
        "failure": None,
        "rate_windows": 1,
        "workload": {"reference_seconds": 60},
    }
    result = result or {"arm": "direct", "mode": "official", "passed": True}
    return "\n".join(
        [
            "R15_POOL_CLOCK " + json.dumps(clock),
            "R15_POOL_RESULT " + json.dumps(result),
            *(["R15_POOL_CLOCK_FAULT {}"] if fault else []),
        ]
    )


def test_host_requires_matching_function_and_clock_reports():
    good = output()
    verify_balanced_clock_output(good, "direct", 1)
    for bad in ("", good + "\n" + good, output(fault=True), output(result={"passed": False})):
        with pytest.raises((AssertionError, KeyError)):
            verify_balanced_clock_output(bad, "direct", 1)
    with pytest.raises(AssertionError):
        verify_balanced_clock_output(good, "direct", 4)
