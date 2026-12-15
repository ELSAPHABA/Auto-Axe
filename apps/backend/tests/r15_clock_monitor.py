"""Test-only fail-closed clock guard for the balanced Linux BFF benchmark.

Samples the runner's own clocks in an independent thread. It neither sets
clocks nor substitutes the diagnostic reference for application timestamps.
Relative screening is not an absolute UTC or separate DB clock certification.
"""

import asyncio
import threading
import time
from dataclasses import asdict

from phase2_clock_preflight import (
    MAX_GAP_NS,
    NS,
    RATE_LIMIT,
    SOAK_WINDOW_NS,
    SoakClockMonitor,
    read_clocks,
    reference_clock,
)

INTERVAL = 0.1
BOUNDARY_TIMEOUT = 2.0


class ClockIntegrityError(RuntimeError):
    pass


class ArmClockEvidence:
    """Pure accumulation; first failure is sticky and includes raw readings."""

    def __init__(self, source):
        self.source = source
        self.monitor = SoakClockMonitor()
        self.latest = None
        self.failure = None
        self.max_step = 0.0
        self.max_gap = 0.0
        self.rate_windows = 0
        self.max_mono_rate = 0.0
        self.max_utc_rate = 0.0
        self.workload_start = None
        self.workload = None

    def fail(self, reason, *, status="inconclusive", **detail):
        if self.failure is None:
            self.failure = {"status": status, "reason": reason, **detail}

    def observe(self, reading):
        if self.failure is not None:
            return
        previous = self.monitor.previous
        evidence = self.monitor.observe(reading)
        self.latest = reading
        self.max_step = max(self.max_step, abs(evidence.get("wall_monotonic_step_seconds", 0)))
        self.max_gap = max(self.max_gap, evidence.get("reference_gap_seconds", 0))
        if "window_seconds" in evidence:
            self.rate_windows += 1
            self.max_mono_rate = max(
                self.max_mono_rate, abs(evidence["monotonic_rate_error_percent"])
            )
            self.max_utc_rate = max(self.max_utc_rate, abs(evidence["utc_rate_error_percent"]))
        if evidence["status"] != "monitoring":
            self.fail(
                **evidence, reading=asdict(reading), previous=asdict(previous) if previous else None
            )
        elif previous is not None and reading.reference_ns - previous.reference_ns > MAX_GAP_NS:
            self.fail("sample_gap", reading=asdict(reading), previous=asdict(previous))

    def begin_workload(self):
        if self.latest is None or self.workload_start is not None:
            self.fail("invalid_workload_start")
        else:
            self.workload_start = self.latest

    def end_workload(self):
        start, end = self.workload_start, self.latest
        if start is None or end is None or self.workload is not None:
            self.fail("invalid_workload_end")
            return
        ref = end.reference_ns - start.reference_ns
        mono = end.monotonic_ns - start.monotonic_ns
        utc = end.utc_ns - start.utc_ns
        self.workload = {
            "reference_seconds": ref / NS,
            "monotonic_seconds": mono / NS,
            "utc_seconds": utc / NS,
        }
        # 60s of application monotonic time is not necessarily 60s of RAW.
        # Allow at most the existing rate tolerance at the 60s boundary.
        if ref < SOAK_WINDOW_NS * (1 - RATE_LIMIT):
            self.fail("short_workload_reference", **self.workload)
            return
        mono_rate, utc_rate = mono / ref - 1, utc / ref - 1
        self.workload.update(
            monotonic_rate_error_percent=mono_rate * 100,
            utc_rate_error_percent=utc_rate * 100,
        )
        if abs(mono_rate) > RATE_LIMIT or abs(utc_rate) > RATE_LIMIT:
            self.fail("workload_rate", status="relative_clock_failed", **self.workload)

    def report(self, completed):
        if completed and self.workload is None:
            self.fail("missing_workload_boundary")
        if completed and not self.rate_windows:
            self.fail("missing_rate_window")
        return {
            "status": self.failure["status"]
            if self.failure
            else "relative_clock_passed"
            if completed
            else "incomplete",
            "reference": self.source,
            "absolute_utc_verified": False,
            "sample_interval_seconds": INTERVAL,
            "checks": self.monitor.checks,
            "max_wall_monotonic_step_seconds": self.max_step,
            "max_reference_gap_seconds": self.max_gap,
            "rate_windows": self.rate_windows,
            "max_abs_monotonic_rate_error_percent": self.max_mono_rate,
            "max_abs_utc_rate_error_percent": self.max_utc_rate,
            "first": asdict(self.monitor.first) if self.monitor.first else None,
            "last": asdict(self.latest) if self.latest else None,
            "workload": self.workload,
            "failure": self.failure,
        }


class ArmClockGuard:
    def __init__(self, source, reference, *, reader=read_clocks, on_failure=None):
        self.evidence = ArmClockEvidence(source)
        self.reference = reference
        self.reader = reader
        self.on_failure = on_failure
        self.fault_emitted = False
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.requested = 0
        self.acknowledged = 0
        self.last_progress = time.monotonic()
        self.thread = threading.Thread(target=self._sample_loop, daemon=True)

    def _emit_fault(self):
        with self.lock:
            if not self.evidence.failure or self.fault_emitted:
                return
            self.fault_emitted = True
            fault = dict(self.evidence.failure)
        if self.on_failure is not None:
            self.on_failure(fault)

    def _sample_loop(self):
        while not self.stop.is_set():
            with self.lock:
                if self.evidence.failure:
                    return
                generation = self.requested
            # Sole clock reader; never hold the evidence lock across a clock
            # read or output. A stuck read must not block the event loop.
            try:
                reading = self.reader(self.reference)
            except Exception as exc:
                with self.lock:
                    self.evidence.fail("clock_read_failed", error_class=type(exc).__name__)
                self._emit_fault()
                return
            with self.lock:
                if self.stop.is_set() or self.evidence.failure:
                    return
                self.evidence.observe(reading)
                self.acknowledged = generation
                self.last_progress = time.monotonic()
                failed = self.evidence.failure is not None
            if failed:
                self._emit_fault()
                return
            self.wake.wait(INTERVAL)
            self.wake.clear()

    async def start(self):
        if self.reference is None:
            with self.lock:
                self.evidence.fail("unsupported_reference")
            self.check()
        self.thread.start()
        await self._boundary()

    def check(self):
        with self.lock:
            if not self.thread.is_alive() and not self.stop.is_set():
                self.evidence.fail("monitor_not_running")
            if time.monotonic() - self.last_progress > MAX_GAP_NS / NS:
                self.evidence.fail("monitor_stale")
            failure = self.evidence.failure
        if failure is not None:
            self._emit_fault()
            raise ClockIntegrityError(f"clock integrity: {failure['reason']}")

    async def _boundary(self, action=None):
        with self.lock:
            self.requested += 1
            requested = self.requested
        self.wake.set()
        try:
            async with asyncio.timeout(BOUNDARY_TIMEOUT):
                while True:
                    self.check()
                    with self.lock:
                        if self.acknowledged >= requested:
                            if action is not None and not self.evidence.failure:
                                action()
                            break
                    await asyncio.sleep(min(INTERVAL, 0.01))
        except TimeoutError:
            with self.lock:
                self.evidence.fail("boundary_timeout")
        self.check()

    async def begin_workload(self):
        await self._boundary(self.evidence.begin_workload)

    async def end_workload(self):
        await self._boundary(self.evidence.end_workload)

    async def final_sample(self):
        await self._boundary()

    def finish(self, completed):
        self.stop.set()
        self.wake.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=BOUNDARY_TIMEOUT)
        with self.lock:
            if self.thread.is_alive():
                self.evidence.fail("monitor_join_timeout")
            report = self.evidence.report(completed)
        self._emit_fault()
        return report


async def run_monitored(operation, emit_report, *, emit_fault=None, guard=None):
    """Reject a failed clock even if the functional worker reports success.

    Watchdog cancels the worker at its next async checkpoint; its finally
    blocks still run. Synchronous fixture work also uses explicit checks.
    Preserve ordinary worker errors and cancellation; host fixture cleanup
    remains the ultimate containment boundary.
    """
    if guard is None:
        guard = ArmClockGuard(*reference_clock(), on_failure=emit_fault)
    completed = False
    report = None

    async def watchdog():
        while True:
            guard.check()
            await asyncio.sleep(INTERVAL)

    try:
        await guard.start()
        async with asyncio.TaskGroup() as group:
            watcher = group.create_task(watchdog())
            try:
                await operation(guard)
                await guard.final_sample()
                completed = True
            finally:
                watcher.cancel()
    finally:
        report = guard.finish(completed)
        emit_report(report)
    if report["status"] != "relative_clock_passed":
        raise ClockIntegrityError(f"clock integrity: {report['status']}")
