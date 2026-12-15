"""Test-only bounded stage profiler for the Linux BFF pool benchmark.

No SQL, parameters, connection strings, cookies or result data are recorded.
Operation spans are client-side wall time; guard/reset include their internal
SQL/transaction work, which is excluded from application SQL/commit/rollback.
Per-handler stage sums are mutually exclusive at the instrumented boundaries.
Arrival-to-handler includes routing/middleware/dependencies/thread scheduling;
thread submission-to-start is a nested subset, NOT another additive component.
"""

from collections import Counter, defaultdict
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from threading import Lock
from time import monotonic, perf_counter, process_time, thread_time

MAX_SAMPLES_PER_LABEL = 50_000
STAGES = ("connect", "checkout", "guard", "sql", "commit", "rollback", "reset", "return")
USERS = {
    "autoaxe_app_runtime": "identity",
    "autoaxe_market_read": "market_read",
    "autoaxe_market_runtime": "writer",
}


def verify_equal_work(result):
    """Strict fixed-count diagnostic gate; never relax the official ABBA."""
    assert result["passed"] is True
    for name in ("http.snapshot", "http.history"):
        assert result["timings"][name]["n"] == 240, name
    assert result["commits"] == dict.fromkeys(("VIX", "UST_10Y", "UST_3M_PAR_YIELD"), 24)
    assert result["heads"] == dict.fromkeys(result["commits"], 444)
    assert result["rollbacks"] == 15 and result["invalidations"] == 576
    assert result["returned_permits"] == 8 and result["runtime_sessions_after_close"] == 0
    stage = result["stage_profile"]
    assert not stage["errors"]
    assert all(not s["omitted_after_cap"] for s in stage["samples"].values())
    for lane, count in (("snapshot", 240), ("history", 240), ("writer", 72)):
        assert stage["samples"][f"handler.{lane}.wall"]["n"] == count
    assert result["resources"]["sample_count"] >= 45
    for role in result["official_workload_stats_including_startup"].values():
        assert not role.get("connections_errors", 0) and not role.get("returns_bad", 0)


class ResourceProfile:
    """Low-rate numeric VM/runner and already-sampled PG occupancy evidence.

    /proc/stat describes the Linux VM, not solely PostgreSQL or Windows.
    cgroup counters are runner-only; missing pressure/cgroup fields stay absent.
    Sample scope includes stream admission/workload/drain, not seeding.
    """

    def __init__(self, summarize):
        self.summarize = summarize
        self.samples = []
        self.next_due = 0.0

    @staticmethod
    def read_optional(path):
        try:
            return Path(path).read_text(encoding="ascii")
        except OSError:
            return ""

    def sample_if_due(self, rows):
        now = monotonic()
        if now < self.next_due or len(self.samples) >= 180:
            return
        self.next_due = now + 1.0
        ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
        memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        cgroup = {}
        for line in self.read_optional("/sys/fs/cgroup/cpu.stat").splitlines():
            key, value = line.split()
            if key in ("usage_usec", "nr_periods", "nr_throttled", "throttled_usec"):
                cgroup[key] = int(value)
        waits = Counter()
        for role, state, wait, count in rows:
            if role in USERS:
                waits["total"] += count
                if state == "active":
                    waits["active"] += count
                    waits[
                        "active."
                        + (
                            wait
                            if wait
                            in (
                                "CPU",
                                "Lock",
                                "IO",
                                "LWLock",
                                "IPC",
                                "Client",
                                "Timeout",
                                "BufferPin",
                                "Activity",
                                "Extension",
                            )
                            else "none_or_other"
                        )
                    ] += count
        self.samples.append(
            {
                "elapsed": now,
                "ticks": ticks,
                "runner_cpu": process_time(),
                "available_kib": int(memory["MemAvailable"].split()[0]),
                "swap_free_kib": int(memory["SwapFree"].split()[0]),
                "cgroup": cgroup,
                "waits": dict(waits),
            }
        )

    def report(self):
        if not self.samples:
            return {"sample_count": 0}
        first, last = self.samples[0], self.samples[-1]
        elapsed = last["elapsed"] - first["elapsed"]
        delta = [b - a for a, b in zip(first["ticks"], last["ticks"], strict=True)]
        ticks = sum(delta)
        waits = sorted({key for s in self.samples for key in s["waits"]})
        return {
            "sample_count": len(self.samples),
            "span_seconds": elapsed,
            "vm_cpu_busy_percent": None
            if ticks <= 0
            else 100 * (ticks - delta[3] - delta[4]) / ticks,
            "vm_iowait_percent": None if ticks <= 0 else 100 * delta[4] / ticks,
            "vm_steal_percent": None if ticks <= 0 else 100 * delta[7] / ticks,
            "runner_mean_cpu_cores": None
            if elapsed <= 0
            else (last["runner_cpu"] - first["runner_cpu"]) / elapsed,
            "min_mem_available_kib": min(s["available_kib"] for s in self.samples),
            "min_swap_free_kib": min(s["swap_free_kib"] for s in self.samples),
            "runner_cgroup_cpu_delta": {
                k: last["cgroup"][k] - v for k, v in first["cgroup"].items() if k in last["cgroup"]
            },
            "pg_sample_mean_occupancy": {
                k: sum(s["waits"].get(k, 0) for s in self.samples) / len(self.samples)
                for k in waits
            },
            "scope": (
                "Approximate 1s samples, VM-wide CPU/memory, runner cgroup only, "
                "PG occupancy samples; not PG CPU, exact waits or Windows host attribution."
            ),
        }


class StageProfile:
    def __init__(self, summarize, *, enhanced=False, guard_waits=False):
        self.summarize = summarize
        self.enabled = True
        self.enhanced = enhanced
        self.guard_waits = guard_waits
        assert not guard_waits or enhanced
        self.guard_frame = ContextVar("r15_profile_guard_frame", default=None)
        self.lock = Lock()
        self.samples = defaultdict(list)
        self.counts = Counter()
        self.errors = Counter()
        self.patches = []
        self.frame = ContextVar("r15_profile_frame", default=None)
        self.phase = ContextVar("r15_profile_phase", default="application")
        self.arrival = ContextVar("r15_profile_arrival", default=None)
        self.tail = defaultdict(list)

    def observe(self, label, milliseconds, error=None):
        if not self.enabled:
            return
        with self.lock:
            self.counts[label] += 1
            if error:
                self.errors[(label, error)] += 1
            if len(self.samples[label]) < MAX_SAMPLES_PER_LABEL:
                self.samples[label].append(milliseconds)

    def patch(self, obj, name, new):
        old = getattr(obj, name)
        self.patches.append((obj, name, old))
        setattr(obj, name, new)

    def close(self):
        self.enabled = False
        for obj, name, old in reversed(self.patches):
            setattr(obj, name, old)
        self.patches.clear()

    def report(self):
        with self.lock:
            return {
                "samples": {
                    label: {
                        **self.summarize(values),
                        "observations": self.counts[label],
                        "omitted_after_cap": self.counts[label] - len(values),
                    }
                    for label, values in sorted(self.samples.items())
                },
                "errors": [
                    {"label": label, "type": kind, "count": count}
                    for (label, kind), count in sorted(self.errors.items())
                ],
                "sample_cap_per_label": MAX_SAMPLES_PER_LABEL,
                "slowest_handler_vectors": dict(self.tail),
                "scope": (
                    "Measured startup/admission+workload+drain only. Client wall spans; "
                    "handler totals cover function entry to return, excluding serialization. "
                    "Stage sums exclusive: guard/reset include internal SQL/rollback; "
                    "sql covers Cursor.execute/executemany only (not fetch/commit), "
                    "connect includes auth; checkout is actual getconn wall, not solely queue. "
                    "Residual is handler wall minus instrumented stage sums; includes "
                    "fetch, Python, other DB operations, instrumentation overhead. "
                    "ASGI arrival-to-handler includes middleware/dependencies/dispatch; "
                    "submission-to-thread-start nested within it for REST. "
                    "SSE scheduling measured from live.run_in_threadpool call, "
                    "not client arrival. All percentiles separately computed, not additive."
                ),
            }

    def role(self, conn):
        try:
            return USERS.get(conn.info.user)
        except Exception:
            return None

    def elapsed(self, stage, role, began, error=None):
        frame = self.frame.get()
        if self.enabled and frame is not None and role:
            lane, totals, _ = frame
            ms = (perf_counter() - began) * 1000
            totals[stage] += ms
            self.observe(f"operation.{lane}.{role}.{stage}", ms, error)

    def run(self, lane, fn, *args, submitted=None, **kwargs):
        if not self.enabled:
            return fn(*args, **kwargs)
        began = perf_counter()
        cpu_began = thread_time()
        arrival = self.arrival.get()
        if lane in ("snapshot", "history") and arrival and arrival[0] == lane:
            self.observe(f"schedule.{lane}.asgi_to_handler", (began - arrival[1]) * 1000)
        if submitted is not None:
            self.observe(f"schedule.{lane}.submit_to_start", (began - submitted) * 1000)
        totals = Counter()
        waits = Counter()
        token = self.frame.set((lane, totals, waits))
        failure = None
        try:
            return fn(*args, **kwargs)
        except BaseException as exc:
            failure = type(exc).__name__
            raise
        finally:
            wall = (perf_counter() - began) * 1000
            cpu = (thread_time() - cpu_began) * 1000
            self.frame.reset(token)
            self.observe(f"handler.{lane}.wall", wall, failure)
            if self.enhanced:
                self.observe(f"handler.{lane}.thread_cpu", cpu)
                self.observe(f"handler.{lane}.nested_driver_wait_count", waits["count"])
                self.observe(f"handler.{lane}.nested_driver_wait_ms", waits["ms"])
            for stage in STAGES:
                self.observe(f"handler.{lane}.sum.{stage}", totals[stage])
            self.observe(f"handler.{lane}.residual", max(0, wall - sum(totals.values())))
            if self.enhanced:
                with self.lock:
                    tail = self.tail[lane]
                    tail.append(
                        {
                            "wall_ms": round(wall, 3),
                            "thread_cpu_ms": round(cpu, 3),
                            "stages_ms": {k: round(totals[k], 3) for k in STAGES},
                            "nested_driver_wait_count": waits["count"],
                            "nested_driver_wait_ms": round(waits["ms"], 3),
                            "residual_ms": round(max(0, wall - sum(totals.values())), 3),
                        }
                    )
                    tail.sort(key=lambda item: item["wall_ms"], reverse=True)
                    del tail[5:]

    def wrap_app(self, app):
        async def asgi(scope, receive, send):
            path = scope.get("path", "")
            lane = None
            if scope["type"] == "http":
                if path == "/api/v1/dashboard/authorized/snapshot":
                    lane = "snapshot"
                elif path.startswith("/api/v1/dashboard/authorized/market/"):
                    lane = "history"
            token = self.arrival.set((lane, perf_counter()) if lane else None)
            try:
                await app(scope, receive, send)
            finally:
                self.arrival.reset(token)

        return asgi

    def install(self):
        # Process-local instrumentation only; use the real synchronous API,
        # actual library getconn and actual production guard/reset functions.
        import fastapi.routing as routing
        import psycopg
        from psycopg_pool import ConnectionPool

        from autoaxe.adapters import authorized_dashboard as live
        from autoaxe.infrastructure import bff_pool

        def method(obj, name, stage, role_of, *, phase=None):
            original = getattr(obj, name)

            @wraps(original)
            def wrapped(target, *args, **kwargs):
                if (
                    not self.enabled
                    or self.frame.get() is None
                    or self.phase.get() != "application"
                ):
                    return original(target, *args, **kwargs)
                role = role_of(target)
                if role is None:
                    return original(target, *args, **kwargs)
                token = self.phase.set(phase) if phase else None
                guard_token = None
                guard_counts = None
                if self.guard_waits and phase == "guard":
                    guard_counts = Counter()
                    guard_token = self.guard_frame.set(guard_counts)
                began = perf_counter()
                error = None
                try:
                    return original(target, *args, **kwargs)
                except BaseException as exc:
                    error = type(exc).__name__
                    raise
                finally:
                    if guard_token is not None:
                        self.guard_frame.reset(guard_token)
                        lane = self.frame.get()[0]
                        label = f"operation.{lane}.{role}.guard_wait"
                        self.observe(label + "_count", guard_counts["count"], error)
                        self.observe(label + "_ms", guard_counts["ms"], error)
                    if token is not None:
                        self.phase.reset(token)
                    self.elapsed(stage, role, began, error)

            self.patch(obj, name, wrapped)

        def pool_role(pool):
            return {"bff-identity": "identity", "bff-market_read": "market_read"}.get(pool.name)

        method(ConnectionPool, "getconn", "checkout", pool_role)
        method(ConnectionPool, "putconn", "return", pool_role)
        method(bff_pool, "_guard", "guard", self.role, phase="guard")
        method(bff_pool, "_reset", "reset", self.role, phase="reset")
        method(psycopg.Cursor, "execute", "sql", lambda cursor: self.role(cursor.connection))
        method(psycopg.Cursor, "executemany", "sql", lambda cursor: self.role(cursor.connection))
        method(psycopg.Connection, "commit", "commit", self.role)
        method(psycopg.Connection, "rollback", "rollback", self.role)

        if self.enhanced:
            original_wait = bff_pool._PoolConnection.wait

            @wraps(original_wait)
            def measured_wait(conn, *args, **kwargs):
                frame = self.frame.get()
                if not self.enabled or frame is None:
                    return original_wait(conn, *args, **kwargs)
                began = perf_counter()
                try:
                    return original_wait(conn, *args, **kwargs)
                finally:
                    # Nested only: not added to exclusive stage totals.
                    ms = (perf_counter() - began) * 1000
                    frame[2]["count"] += 1
                    frame[2]["ms"] += ms
                    guard_counts = self.guard_frame.get() if self.guard_waits else None
                    if guard_counts is not None:
                        guard_counts["count"] += 1
                        guard_counts["ms"] += ms

            self.patch(bff_pool._PoolConnection, "wait", measured_wait)

        # FastAPI delegates the actual sync endpoint callable to this function.
        # Handle both the direct-call form and the current _run_sync_endpoint
        # trampoline; never change route definitions or dependency signatures.
        rest_threadpool = routing.run_in_threadpool

        @wraps(rest_threadpool)
        async def rest_dispatch(fn, *args, **kwargs):
            endpoint = kwargs.get("function", fn)
            lane = {
                "snapshot": "snapshot",
                "list_authorized_market_observations": "history",
            }.get(getattr(endpoint, "__name__", ""))
            if not self.enabled or lane is None:
                return await rest_threadpool(fn, *args, **kwargs)
            submitted = perf_counter()

            def entered():
                return self.run(lane, fn, *args, submitted=submitted, **kwargs)

            return await rest_threadpool(entered)

        self.patch(routing, "run_in_threadpool", rest_dispatch)
        sse_threadpool = live.run_in_threadpool

        @wraps(sse_threadpool)
        async def sse_dispatch(fn, *args, **kwargs):
            if not self.enabled or fn is not live.read_snapshot:
                return await sse_threadpool(fn, *args, **kwargs)
            lane = "sse_initial" if kwargs.get("touch") else "sse_poll"
            submitted = perf_counter()

            def entered():
                return self.run(lane, fn, *args, submitted=submitted, **kwargs)

            return await sse_threadpool(entered)

        self.patch(live, "run_in_threadpool", sse_dispatch)
