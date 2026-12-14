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
from threading import Lock
from time import perf_counter

MAX_SAMPLES_PER_LABEL = 50_000
STAGES = ("connect", "checkout", "guard", "sql", "commit", "rollback", "reset", "return")
USERS = {
    "autoaxe_app_runtime": "identity",
    "autoaxe_market_read": "market_read",
    "autoaxe_market_runtime": "writer",
}


class StageProfile:
    def __init__(self, summarize):
        self.summarize = summarize
        self.enabled = True
        self.lock = Lock()
        self.samples = defaultdict(list)
        self.counts = Counter()
        self.errors = Counter()
        self.patches = []
        self.frame = ContextVar("r15_profile_frame", default=None)
        self.phase = ContextVar("r15_profile_phase", default="application")
        self.arrival = ContextVar("r15_profile_arrival", default=None)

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
            lane, totals = frame
            ms = (perf_counter() - began) * 1000
            totals[stage] += ms
            self.observe(f"operation.{lane}.{role}.{stage}", ms, error)

    def run(self, lane, fn, *args, submitted=None, **kwargs):
        if not self.enabled:
            return fn(*args, **kwargs)
        began = perf_counter()
        arrival = self.arrival.get()
        if lane in ("snapshot", "history") and arrival and arrival[0] == lane:
            self.observe(f"schedule.{lane}.asgi_to_handler", (began - arrival[1]) * 1000)
        if submitted is not None:
            self.observe(f"schedule.{lane}.submit_to_start", (began - submitted) * 1000)
        totals = Counter()
        token = self.frame.set((lane, totals))
        failure = None
        try:
            return fn(*args, **kwargs)
        except BaseException as exc:
            failure = type(exc).__name__
            raise
        finally:
            wall = (perf_counter() - began) * 1000
            self.frame.reset(token)
            self.observe(f"handler.{lane}.wall", wall, failure)
            for stage in STAGES:
                self.observe(f"handler.{lane}.sum.{stage}", totals[stage])
            self.observe(f"handler.{lane}.residual", max(0, wall - sum(totals.values())))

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
                began = perf_counter()
                error = None
                try:
                    return original(target, *args, **kwargs)
                except BaseException as exc:
                    error = type(exc).__name__
                    raise
                finally:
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
