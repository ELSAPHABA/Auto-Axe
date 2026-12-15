"""Offline screening of recorded clock traces, not an operational acceptance gate."""

import argparse
import json
from bisect import bisect_left
from pathlib import Path

from phase2_clock_preflight import MAX_GAP_NS, MAX_READ_SPAN_NS, NS, RATE_LIMIT, STEP_LIMIT_NS


def review_trace(readings, seconds=90):
    """Recompute signed steps, total and rolling rates from raw numeric samples."""
    assert seconds >= 60
    assert RATE_LIMIT == 1 / 200
    reasons = set()
    if len(readings) != seconds * 4 + 1:
        reasons.add("sample_count")
    if len(readings) < 2:
        return {
            "status": "inconclusive",
            "reasons": sorted(reasons | {"insufficient_data"}),
            "absolute_utc_verified": False,
        }
    refs = [r["reference_ns"] for r in readings]
    if any(not 0 <= r["span_ns"] <= MAX_READ_SPAN_NS for r in readings):
        reasons.add("read_span")
    gaps = [b - a for a, b in zip(refs, refs[1:], strict=False)]
    if any(not 0 < g <= MAX_GAP_NS for g in gaps):
        reasons.add("reference_gap")
    if refs[-1] - refs[0] < seconds * NS * (1 - RATE_LIMIT):
        reasons.add("short_reference_window")
    if reasons:
        return {
            "status": "inconclusive",
            "reasons": sorted(reasons),
            "absolute_utc_verified": False,
        }

    def rates(a, b):
        span = refs[b] - refs[a]
        return span, {
            k: readings[b][k + "_ns"] - readings[a][k + "_ns"] - span for k in ("mono", "utc")
        }

    def exceeds_limit(delta, span):
        # Inclusive 0.5% boundary, without floating-point subtraction error.
        return 200 * abs(delta) > span

    steps = []
    for a, b in zip(readings, readings[1:], strict=False):
        mono = b["mono_ns"] - a["mono_ns"]
        utc = b["utc_ns"] - a["utc_ns"]
        if mono < 0 or utc < 0:
            reasons.add("backward_clock")
        delta = utc - mono
        if abs(delta) > STEP_LIMIT_NS:
            steps.append({"utc_ns": b["utc_ns"], "signed_step_ns": delta})
    if steps:
        reasons.add("wall_step")
    total_span, total = rates(0, len(readings) - 1)
    for name, value in total.items():
        if exceeds_limit(value, total_span):
            reasons.add(name + "_rate")
    rolling = {}
    for seconds_in_window in (30, 60):
        window = seconds_in_window * NS
        blocks = []
        for i, ref in enumerate(refs):
            j = bisect_left(refs, ref + window, i + 1)
            if j < len(refs):
                blocks.append(rates(i, j))
        if not blocks:
            return {
                "status": "inconclusive",
                "reasons": sorted(reasons | {"missing_rolling_window"}),
                "absolute_utc_verified": False,
            }
        result = {}
        for key in ("mono", "utc"):
            values = [r[key] / span for span, r in blocks]
            result[key] = {
                "min_percent": 100 * min(values),
                "max_percent": 100 * max(values),
            }
            if any(exceeds_limit(r[key], span) for span, r in blocks):
                reasons.add(f"rolling_{seconds_in_window}s_{key}_rate")
        rolling[str(seconds_in_window)] = {
            "count": len(blocks),
            "min_span_seconds": min(span for span, _ in blocks) / NS,
            "max_span_seconds": max(span for span, _ in blocks) / NS,
            **result,
        }
    return {
        "status": "relative_clock_failed" if reasons else "relative_clock_passed",
        "reasons": sorted(reasons),
        "samples": len(readings),
        "reference_seconds": (refs[-1] - refs[0]) / NS,
        "max_reference_gap_ns": max(gaps),
        "max_read_span_ns": max(r["span_ns"] for r in readings),
        "total_rate_percent": {key: 100 * value / total_span for key, value in total.items()},
        "wall_steps": steps,
        "rolling": rolling,
        "absolute_utc_verified": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--seconds", type=int, default=90)
    args = parser.parse_args()
    body = json.loads(args.path.read_text(encoding="utf-8"))
    result = review_trace(body["readings"], args.seconds)
    print(json.dumps(result, sort_keys=True))
    return {"relative_clock_passed": 0, "relative_clock_failed": 1, "inconclusive": 2}[
        result["status"]
    ]


if __name__ == "__main__":
    raise SystemExit(main())
