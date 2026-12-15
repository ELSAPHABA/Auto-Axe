"""Test-only bounded inventory and request timing correlation; no data payloads."""

from collections import Counter
from threading import Lock
from time import monotonic

ROLES = {"autoaxe_app_runtime": "identity", "autoaxe_market_read": "market_read"}
FIELDS = (
    "pool_min",
    "pool_max",
    "pool_size",
    "pool_available",
    "requests_waiting",
    "connections_num",
    "connections_errors",
    "requests_num",
    "requests_queued",
    "requests_wait_ms",
)


class InventoryProfile:
    def __init__(self, summarize, *, clock=monotonic):
        self.clock = clock
        self.summarize = summarize
        self.anchor = clock()
        self.lock = Lock()
        self.phase = "startup"
        self.markers = {}
        self.samples = []
        self.requests = []
        self.next_due = 0.0
        self.omitted = 0

    def mark(self, phase):
        with self.lock:
            assert phase not in self.markers
            self.phase = phase
            self.markers[phase] = self.clock() - self.anchor

    def sample(self, get_stats, rows, *, force=False):
        # Poll library stats only after the rate gate; no extra SQL.
        with self.lock:
            now = self.clock() - self.anchor
            if not force and now < self.next_due:
                return
            self.next_due = now + 0.25
            if len(self.samples) >= 600:
                self.omitted += 1
                return
            stats = get_stats()
            counts = Counter()
            for role, _state, _wait, count in rows or ():
                if role in ROLES:
                    counts[ROLES[role]] += count
            self.samples.append(
                {
                    "t": now,
                    "phase": self.phase,
                    "roles": {
                        role: {k: int(values.get(k, 0)) for k in FIELDS}
                        for role, values in stats.items()
                    },
                    "pg_sessions": dict(counts) if rows is not None else None,
                }
            )

    def request(self, label, began, ended):
        assert label in ("http.snapshot", "http.history") and ended >= began
        with self.lock:
            if len(self.requests) >= 480:
                self.omitted += 1
                return
            self.requests.append((label, began - self.anchor, (ended - began) * 1000))

    def report(self):
        with self.lock:
            rows = list(self.samples)
            requests = list(self.requests)
            markers = dict(self.markers)
            omitted = self.omitted
        # pool_size may include in-progress creation; actual PG session counts
        # are only sampled observations, not proof of readiness or a causal effect.
        full = [
            r
            for r in rows
            if r["pg_sessions"] is not None
            and all(r["pg_sessions"].get(role, 0) == 4 for role in ROLES.values())
        ]
        first_full = full[0]["t"] if full else None
        underfull = [
            r["t"]
            for r in rows
            if r["pg_sessions"] is not None
            and any(r["pg_sessions"].get(role, 0) != 4 for role in ROLES.values())
        ]
        bins = {}
        for label in ("http.snapshot", "http.history"):
            selected = [(t, ms) for lane, t, ms in requests if lane == label]
            before = [ms for t, ms in selected if first_full is None or t < first_full]
            after = [ms for t, ms in selected if first_full is not None and t >= first_full]
            # A fixed first-10-second cohort remains interpretable if all four
            # connections appear before the first HTTP request.
            start = markers.get("workload")
            early = [ms for t, ms in selected if start is not None and t < start + 10]
            late = [ms for t, ms in selected if start is not None and t >= start + 10]
            bins[label] = {
                "before_first_full": self.summarize(before),
                "after_first_full": self.summarize(after),
                "first_10s": self.summarize(early),
                "after_10s": self.summarize(late),
                "slowest": [
                    {"t": t, "ms": ms}
                    for t, ms in sorted(selected, key=lambda x: x[1], reverse=True)[:12]
                ],
            }
        return {
            "markers": markers,
            "samples": rows,
            "request_count": len(requests),
            "omitted": omitted,
            "first_full_observed": first_full,
            "last_underfull_before_first_full": max(
                (t for t in underfull if first_full is None or t < first_full), default=None
            ),
            "underfull_samples_after_first_full": sum(
                first_full is not None and t > first_full for t in underfull
            ),
            "bins": bins,
            "full_samples": len(full),
            "scope": (
                "Relative monotonic time from app startup; sampled PG session counts, "
                "not availability or causal attribution."
            ),
        }


def verify_inventory(result):
    report = result["inventory_profile"]
    assert report["omitted"] == 0 and report["request_count"] == 480
    assert set(report["markers"]) == {"admission", "workload", "drain", "end"}
    markers = report["markers"]
    assert 0 <= markers["admission"] <= markers["workload"] < markers["drain"] <= markers["end"]
    samples = report["samples"]
    assert len(samples) >= 45
    assert samples[0]["phase"] == "admission"
    assert all(a["t"] <= b["t"] for a, b in zip(samples, samples[1:], strict=False))
    for row in samples:
        assert markers[row["phase"]] <= row["t"] <= markers["end"]
        assert set(row["roles"]) == set(ROLES.values())
        assert all(
            r["pool_min"] == 1
            and r["pool_max"] == 4
            and 0 <= r["pool_available"] <= r["pool_size"] <= 4
            for r in row["roles"].values()
        )
    for role in ROLES.values():
        assert samples[0]["roles"][role]["pool_size"] == 1
        assert samples[0]["roles"][role]["pool_available"] == 1
    for lane in ("http.snapshot", "http.history"):
        bins = report["bins"][lane]
        assert bins["before_first_full"]["n"] + bins["after_first_full"]["n"] == 240
        assert bins["first_10s"]["n"] + bins["after_10s"]["n"] == 240
