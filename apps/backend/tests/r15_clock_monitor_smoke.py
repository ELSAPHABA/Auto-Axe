"""Explicit no-DB smoke of the real clock guard in an isolated Linux runner.

The injection changes only the diagnostic Reading returned by the sampler,
never the OS, application, or database clock. Exit 1 is the expected outcome
for --inject; do not convert that run into a healthy clock result.
"""

import asyncio
import json
import sys
from dataclasses import replace
from threading import Event, Lock

from phase2_clock_preflight import NS, read_clocks, reference_clock
from r15_clock_monitor import ArmClockGuard, run_monitored

EMIT_LOCK = Lock()


def emit(label, data):
    with EMIT_LOCK:
        print(label + " " + json.dumps(data, sort_keys=True), flush=True)


async def main(inject):
    injection = Event()
    source, reference = reference_clock()

    def reader(ref):
        sample = read_clocks(ref)
        if injection.is_set():
            return replace(sample, utc_ns=sample.utc_ns - 2 * NS)
        return sample

    guard = ArmClockGuard(
        source,
        reference,
        reader=reader,
        on_failure=lambda data: emit("R15_CLOCK_SMOKE_FAULT", data),
    )

    async def operation(clock):
        try:
            await clock.begin_workload()
            if inject:
                injection.set()
            await asyncio.sleep(60)
            await clock.end_workload()
        finally:
            emit("R15_CLOCK_SMOKE_CLEANUP", {"ran": True})

    await run_monitored(operation, lambda data: emit("R15_CLOCK_SMOKE_RESULT", data), guard=guard)


if __name__ == "__main__":
    assert sys.platform.startswith("linux")
    assert sys.argv[1:] in (["--healthy"], ["--inject"])
    asyncio.run(main("--inject" in sys.argv))
