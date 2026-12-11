"""Read-only relative clock diagnostics; not an R14 acceptance substitute."""

import argparse
import json
import sys
import time
from dataclasses import dataclass

NS = 1_000_000_000
RATE_LIMIT = 0.005  # Gross rate error screening, not an absolute UTC accuracy SLA.
STEP_LIMIT_NS = 250_000_000
MAX_READ_SPAN_NS = 100_000_000
MAX_GAP_NS = 5 * NS
SOAK_WINDOW_NS = 60 * NS
SOAK_GAP_NS = 90 * NS


@dataclass(frozen=True)
class Reading:
    reference_ns: int
    monotonic_ns: int
    utc_ns: int
    read_span_ns: int = 0


def reference_clock():
    if sys.platform == "win32":
        return "windows_perf_counter", time.perf_counter_ns
    if sys.platform.startswith("linux") and hasattr(time, "CLOCK_MONOTONIC_RAW"):
        return "linux_monotonic_raw", lambda: time.clock_gettime_ns(time.CLOCK_MONOTONIC_RAW)
    return None, None


def read_clocks(reference):
    before = reference()
    mono = time.monotonic_ns()
    utc = time.time_ns()
    after = reference()
    return Reading((before + after) // 2, mono, utc, after - before)


class SoakClockMonitor:
    """Bounded, read-only screening at completed-cycle boundaries."""

    def __init__(self):
        self.first = None
        self.previous = None
        self.anchor = None
        self.checks = 0

    def observe(self, reading: Reading) -> dict:
        self.checks += 1
        result = {"checks": self.checks, "absolute_utc_verified": False}
        if not 0 <= reading.read_span_ns <= MAX_READ_SPAN_NS:
            return result | {"status": "inconclusive", "reason": "read_span"}
        if self.first is None:
            self.first = self.previous = self.anchor = reading
            return result | {"status": "monitoring"}
        prev = self.previous
        self.previous = reading
        ref = reading.reference_ns - prev.reference_ns
        mono = reading.monotonic_ns - prev.monotonic_ns
        utc = reading.utc_ns - prev.utc_ns
        result |= {
            "reference_gap_seconds": round(ref / NS, 6),
            "wall_monotonic_step_seconds": round((utc - mono) / NS, 6),
            "reference_elapsed_seconds": round(
                (reading.reference_ns - self.first.reference_ns) / NS, 6
            ),
            "monotonic_elapsed_seconds": round(
                (reading.monotonic_ns - self.first.monotonic_ns) / NS, 6
            ),
            "utc_elapsed_seconds": round((reading.utc_ns - self.first.utc_ns) / NS, 6),
        }
        if not 0 < ref <= SOAK_GAP_NS:
            return result | {"status": "inconclusive", "reason": "reference_gap"}
        if mono < 0 or utc < 0:
            return result | {"status": "relative_clock_failed", "reason": "backward_clock"}
        if abs(utc - mono) > STEP_LIMIT_NS:
            return result | {"status": "relative_clock_failed", "reason": "wall_step"}
        window = reading.reference_ns - self.anchor.reference_ns
        if window >= SOAK_WINDOW_NS:
            mono_rate = (reading.monotonic_ns - self.anchor.monotonic_ns) / window - 1
            utc_rate = (reading.utc_ns - self.anchor.utc_ns) / window - 1
            result |= {
                "window_seconds": round(window / NS, 6),
                "monotonic_rate_error_percent": round(mono_rate * 100, 6),
                "utc_rate_error_percent": round(utc_rate * 100, 6),
            }
            if abs(mono_rate) > RATE_LIMIT:
                return result | {"status": "relative_clock_failed", "reason": "monotonic_rate"}
            if abs(utc_rate) > RATE_LIMIT:
                return result | {"status": "relative_clock_failed", "reason": "utc_rate"}
            self.anchor = reading
        return result | {"status": "monitoring"}


def summarize(readings: list[Reading], expected_seconds: int) -> dict:
    result = {
        "status": "inconclusive",
        "absolute_utc_verified": False,
        "samples": len(readings),
        "rate_limit_percent": RATE_LIMIT * 100,
        "wall_step_limit_seconds": STEP_LIMIT_NS / NS,
    }
    if len(readings) != expected_seconds + 1:
        return result | {"reason": "sample_count"}
    if any(not 0 <= r.read_span_ns <= MAX_READ_SPAN_NS for r in readings):
        return result | {"reason": "read_span"}
    gaps = [
        (b.reference_ns - a.reference_ns, b.monotonic_ns - a.monotonic_ns, b.utc_ns - a.utc_ns)
        for a, b in zip(readings, readings[1:], strict=False)
    ]
    if any(not 0 < ref <= MAX_GAP_NS for ref, _, _ in gaps):
        return result | {"reason": "reference_gap"}
    reference, mono, utc = (sum(x) for x in zip(*gaps, strict=True))
    if reference < expected_seconds * NS * 0.9:
        return result | {"reason": "short_reference_window"}
    step = max(abs(wall - elapsed) for _, elapsed, wall in gaps)
    result |= {
        "reference_seconds": round(reference / NS, 6),
        "monotonic_seconds": round(mono / NS, 6),
        "utc_seconds": round(utc / NS, 6),
        "monotonic_rate_error_percent": round((mono / reference - 1) * 100, 6),
        "utc_rate_error_percent": round((utc / reference - 1) * 100, 6),
        "max_wall_monotonic_step_seconds": round(step / NS, 6),
    }
    reasons = []
    if any(elapsed < 0 or wall < 0 for _, elapsed, wall in gaps):
        reasons.append("backward_clock")
    if abs(mono / reference - 1) > RATE_LIMIT:
        reasons.append("monotonic_rate")
    if abs(utc / reference - 1) > RATE_LIMIT:
        reasons.append("utc_rate")
    if step > STEP_LIMIT_NS:
        reasons.append("wall_step")
    return result | {
        "status": "relative_clock_failed" if reasons else "relative_clock_passed",
        "reasons": reasons,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seconds", type=int, default=30, choices=range(10, 301), metavar="10..300"
    )
    args = parser.parse_args()
    source, reference = reference_clock()
    if reference is None:
        report = {"status": "inconclusive", "reason": "unsupported_reference"}
    else:
        try:
            readings = [read_clocks(reference)]
            for _ in range(args.seconds):
                time.sleep(1)
                readings.append(read_clocks(reference))
            report = summarize(readings, args.seconds)
        except (OSError, ValueError):
            report = {"status": "inconclusive", "reason": "clock_read_failed"}
    report.update(reference=source, absolute_utc_verified=False)
    print(json.dumps(report, sort_keys=True))
    return {"relative_clock_passed": 0, "relative_clock_failed": 1, "inconclusive": 2}[
        report["status"]
    ]


if __name__ == "__main__":
    sys.exit(main())
