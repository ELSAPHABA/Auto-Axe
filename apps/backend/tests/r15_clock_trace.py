"""Read-only clock attribution trace, separate from existing acceptance monitors."""

import argparse
import json
import sys
import time

from phase2_clock_preflight import NS, reference_clock


def auxiliary_clock():
    if sys.platform.startswith("linux") and hasattr(time, "CLOCK_BOOTTIME"):
        return "linux_boottime", lambda: time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if sys.platform == "win32":
        import ctypes

        tick = ctypes.windll.kernel32.GetTickCount64
        tick.restype = ctypes.c_uint64
        return "windows_tick_count", lambda: tick() * 1_000_000
    return None, None


def read_sample(reference, auxiliary):
    before = reference()
    mono = time.monotonic_ns()
    utc = time.time_ns()
    aux = auxiliary() if auxiliary else None
    after = reference()
    return {
        "reference_ns": (before + after) // 2,
        "mono_ns": mono,
        "utc_ns": utc,
        "aux_ns": aux,
        "span_ns": after - before,
    }


def analyze(samples):
    assert len(samples) >= 2
    first, last = samples[0], samples[-1]
    intervals = []
    for a, b in zip(samples, samples[1:], strict=False):
        raw = b["reference_ns"] - a["reference_ns"]
        mono = b["mono_ns"] - a["mono_ns"]
        wall = b["utc_ns"] - a["utc_ns"]
        aux = None if b["aux_ns"] is None else b["aux_ns"] - a["aux_ns"]
        intervals.append(
            {
                "utc_ns": b["utc_ns"],
                "ref_ns": raw,
                "mono_ns": mono,
                "utc_delta_ns": wall,
                "utc_minus_mono_ns": wall - mono,
                "mono_minus_ref_ns": mono - raw,
                "aux_minus_mono_ns": None if aux is None else aux - mono,
            }
        )
    elapsed = last["reference_ns"] - first["reference_ns"]
    assert elapsed > 0
    total = {
        "reference_seconds": elapsed / NS,
        "mono_seconds": (last["mono_ns"] - first["mono_ns"]) / NS,
        "utc_seconds": (last["utc_ns"] - first["utc_ns"]) / NS,
        "aux_seconds": None if last["aux_ns"] is None else (last["aux_ns"] - first["aux_ns"]) / NS,
    }
    return {
        "samples": len(samples),
        **total,
        "mono_rate_percent": 100 * (total["mono_seconds"] / total["reference_seconds"] - 1),
        "utc_rate_percent": 100 * (total["utc_seconds"] / total["reference_seconds"] - 1),
        "max_read_span_ns": max(r["span_ns"] for r in samples),
        "max_reference_gap_ns": max(r["ref_ns"] for r in intervals),
        "invalid_reference_intervals": sum(r["ref_ns"] <= 0 for r in intervals),
        "largest_wall_steps": sorted(
            intervals, key=lambda r: abs(r["utc_minus_mono_ns"]), reverse=True
        )[:5],
        "largest_relative_rate_steps": sorted(
            intervals, key=lambda r: abs(r["mono_minus_ref_ns"]), reverse=True
        )[:5],
        "absolute_utc_verified": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, choices=range(10, 121), default=90)
    args = parser.parse_args()
    name, reference = reference_clock()
    aux_name, auxiliary = auxiliary_clock()
    if reference is None:
        raise SystemExit("unsupported reference")
    samples = [read_sample(reference, auxiliary)]
    for _ in range(args.seconds * 4):
        time.sleep(0.25)
        samples.append(read_sample(reference, auxiliary))
    print(
        json.dumps(
            {
                "reference": name,
                "auxiliary": aux_name,
                "summary": analyze(samples),
                "readings": samples,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
