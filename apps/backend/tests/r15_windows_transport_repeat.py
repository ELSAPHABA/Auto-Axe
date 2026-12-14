"""Opt-in repetition of the unchanged native Windows transport diagnostic.

Run from apps/backend with the backend interpreter:
  python tests/r15_windows_transport_repeat.py --rounds 30 --output .pytest_cache/transport.jsonl

Each attempt is independent, never retried or xfailed. Preserve the original
test's stdout, callback traceback, and cleanup evidence in JSON lines.
"""

import argparse
import io
import json
import sys
import time
import traceback
from collections import Counter, defaultdict
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from test_r15_windows_transport import test_natural_loopback_shutdown

MODES = ("server_close", "server_abort", "peer_fin", "peer_reset", "peer_reset_write_abort")
LOOPS = ("proactor", "selector")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, required=True, choices=range(1, 31))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("native Windows only")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    totals = defaultdict(Counter)
    durations = defaultdict(list)
    incomplete_cleanup = False
    with args.output.open("x", encoding="utf-8") as output:
        for round_number in range(1, args.rounds + 1):
            for mode in MODES:
                for loop_kind in LOOPS:
                    stdout = io.StringIO()
                    stderr = io.StringIO()
                    failure = None
                    before = time.perf_counter()
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        try:
                            # Use the exact existing loop factory and natural_case.
                            test_natural_loopback_shutdown(loop_kind, mode)
                        except Exception:
                            failure = traceback.format_exc()
                    duration = time.perf_counter() - before
                    events = {}
                    for line in stdout.getvalue().splitlines():
                        if line.startswith("WINDOWS_TRANSPORT_"):
                            label, payload = line.split(" ", 1)
                            events[label] = json.loads(payload)
                    cleanup = events.get("WINDOWS_TRANSPORT_CLEANUP", {})
                    terminal = events.get("WINDOWS_TRANSPORT_AFTER", {})
                    timeout = events.get("WINDOWS_TRANSPORT_LOST_TIMEOUT", {})
                    callbacks = terminal.get("callback_errors", []) + timeout.get(
                        "callback_errors", []
                    )
                    cleanup_ok = cleanup.get("active") == 0
                    record = {
                        "round": round_number,
                        "mode": mode,
                        "loop": loop_kind,
                        "elapsed_s": duration,
                        "passed": failure is None,
                        "failure": failure,
                        "events": events,
                        "stdout": stdout.getvalue(),
                        "stderr": stderr.getvalue(),
                        "cleanup_ok": cleanup_ok,
                    }
                    output.write(json.dumps(record, sort_keys=True) + "\n")
                    output.flush()
                    key = f"{mode}/{loop_kind}"
                    counts = totals[key]
                    counts["cases"] += 1
                    counts["passed" if failure is None else "failed"] += 1
                    counts["lost_timeout"] += bool(timeout)
                    counts["fin_timeout"] += mode == "peer_fin" and bool(timeout)
                    counts["callback_error_cases"] += bool(callbacks or stderr.getvalue())
                    counts["winerror10022_cases"] += any(
                        entry.get("winerror") == 10022 for entry in callbacks
                    ) or "WinError 10022" in (stderr.getvalue() + (failure or ""))
                    counts["cleanup_ok"] += cleanup_ok
                    counts["rescued"] += bool(cleanup.get("rescued"))
                    durations[key].append(duration)
                    if failure is not None or not cleanup_ok:
                        print("FAILURE", json.dumps(record, sort_keys=True), flush=True)
                    if not cleanup_ok:
                        # Do not launch additional cases after incomplete cleanup.
                        incomplete_cleanup = True
                        break
                if incomplete_cleanup:
                    break
            print(
                f"ROUND {round_number}/{args.rounds} "
                f"cases={sum(c['cases'] for c in totals.values())} "
                f"failures={sum(c['failed'] for c in totals.values())} "
                f"elapsed={time.perf_counter() - started:.3f}s",
                flush=True,
            )
            if incomplete_cleanup:
                break
    summary = {
        key: {
            **counts,
            "duration_min_s": min(durations[key]),
            "duration_max_s": max(durations[key]),
            "duration_total_s": sum(durations[key]),
        }
        for key, counts in totals.items()
    }
    print("SUMMARY", json.dumps(summary, sort_keys=True), flush=True)
    print(f"EVIDENCE {args.output} elapsed={time.perf_counter() - started:.3f}s", flush=True)
    return int(incomplete_cleanup or any(c["failed"] for c in totals.values()))


if __name__ == "__main__":
    raise SystemExit(main())
