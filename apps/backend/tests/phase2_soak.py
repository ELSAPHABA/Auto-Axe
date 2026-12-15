"""Explicit local, real-time R14 fixture soak. No operational DSNs or provider I/O."""

import argparse
import json
import math
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
from collections import Counter
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import docker
import httpx
import psycopg
import psycopg.waiting
import uvicorn
from phase2_clock_preflight import SoakClockMonitor, read_clocks, reference_clock
from psycopg.types.json import Jsonb
from r15_shutdown_probe import DiagnosticServer

from autoaxe.adapters import authorized_dashboard as live
from autoaxe.adapters.authorized_dashboard import database_failure_code
from autoaxe.application import pizzint_poll, scrape_broker
from autoaxe.application.collection import FetchError
from autoaxe.application.polling import CADENCE, tick
from autoaxe.domain.catalog import catalog
from autoaxe.domain.market import Candidate
from autoaxe.entrypoints.api import create_app
from autoaxe.infrastructure.db_bootstrap import provision
from autoaxe.infrastructure.market_store import set_permission, verify_connection
from autoaxe.infrastructure.sessions import create_session, revoke

ROOT = Path(__file__).resolve().parents[3]
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
FIXTURE = "FIXTURE_PRICE"
RATIO = "BINANCE_GLOBAL_ACCOUNTS_BTCUSDT"
PIZZA = pizzint_poll.SERIES
TOSS = "UST_2Y_TOSS"
SERIES = (FIXTURE, RATIO, PIZZA, TOSS)
PERIOD = 5
SAMPLE_PERIOD = 60
MAX_GAP = 90
PATH = "/api/v1/dashboard/authorized/"


class SoakFailure(RuntimeError):
    """Only fixed, secret-free diagnostic messages from this runner."""


def require(condition, message):
    if not condition:
        raise SoakFailure(message)


class SoakClockEvidence:
    """Retain the first observed failure through fixture setup and cleanup."""

    def __init__(self, state, source, reference):
        self.state = state
        self.source = source
        self.reference = reference
        self.monitor = SoakClockMonitor()
        self.failed = False

    def check(self, stage):
        if self.failed:
            raise SoakFailure("clock monitor detected anomaly")
        try:
            evidence = self.monitor.observe(read_clocks(self.reference))
        except (OSError, ValueError):
            evidence = {"status": "inconclusive", "reason": "clock_read_failed"}
        self.state["clock_monitor"] = evidence | {"reference": self.source, "stage": stage}
        self.failed = evidence["status"] != "monitoring"
        require(not self.failed, "clock monitor detected anomaly")


def shutdown_resources(server, thread, completed, admin):
    """Check real listener/task completion and DB/admission return before PG removal."""
    report = server.shutdown_report(completed=completed and not thread.is_alive(), strict=True)
    deadline = time.monotonic() + 5
    while True:
        permits = 0
        while live._connections.acquire(blocking=False):
            permits += 1
        for _ in range(permits):
            live._connections.release()
        with psycopg.connect(admin, connect_timeout=3, autocommit=True) as conn:
            count = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)",
                (["autoaxe_market_read", "autoaxe_market_runtime", "autoaxe_app_runtime"],),
            ).fetchone()[0]
        report.update(returned_permits=permits, runtime_sessions=count)
        if (permits, count) == (8, 0) or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    report["resources_returned"] = (permits, count) == (8, 0)
    return report


def finalize_cleanup(state, outcome, cleanup_errors):
    state["pre_cleanup_outcome"] = outcome
    if not cleanup_errors and outcome in ("smoke_passed", "soak_passed", "deadline_passed"):
        state["final_ledger"] = state["pre_acceptance_ledger"]
    else:
        state.pop("final_ledger", None)
    state.update(
        status=outcome if not cleanup_errors else "failed",
        cleanup_errors=cleanup_errors,
        finished_at=datetime.now(UTC).isoformat(),
    )


def sse_reason(payload):
    """Retain only a known resync reason, not arbitrary wire payloads."""
    try:
        data = json.loads(payload[6:]) if payload.startswith("data: ") else {}
        reason = data.get("reason") if isinstance(data, dict) else None
    except ValueError:
        reason = None
    allowed = {
        "authorization_changed",
        "version_reset",
        "replay_overflow",
        "version_gap",
        "authority_unavailable",
    }
    return reason if isinstance(reason, str) and reason in allowed else "unknown"


def failure_site(error):
    """Record the deepest allowlisted project source location, never exception text."""
    site = "unknown"
    for frame, lineno in traceback.walk_tb(error.__traceback__):
        if frame.f_code.co_name == "traced_connect":
            continue
        name = source_alias(frame.f_code.co_filename)
        if name is not None:
            site = f"{name}:{lineno}"
    return site


@lru_cache(maxsize=128)
def source_alias(filename):
    src = ROOT / "apps/backend/src/autoaxe"
    paths = {
        Path(__file__).resolve(): "soak",
        **{
            (src / f"application/{name}.py").resolve(): name
            for name in ("polling", "market_worker", "pizzint_poll", "scrape_broker")
        },
        **{
            (src / f"infrastructure/{name}.py").resolve(): name
            for name in ("market_store", "jobs", "db_bootstrap", "sessions")
        },
        (src / "adapters/authorized_dashboard.py").resolve(): "authorized_dashboard",
    }
    return paths.get(Path(filename).resolve())


def failure_detail(error):
    """Fixed diagnostic categories; do not persist raw libpq messages."""
    if isinstance(error, psycopg.errors.ConnectionTimeout):
        return "connection_timeout"
    if not isinstance(error, psycopg.OperationalError):
        return "database" if isinstance(error, psycopg.Error) else "internal"
    message = str(error).lower()
    for detail, patterns in (
        ("connection_timeout", ("timeout expired", "connection timed out")),
        ("connection_refused", ("connection refused",)),
        ("connection_lost", ("server closed the connection", "connection reset", "broken pipe")),
        ("connection_closed", ("connection is closed", "no connection to the server")),
        ("receive_failed", ("could not receive data",)),
        ("send_failed", ("could not send data",)),
    ):
        if any(pattern in message for pattern in patterns):
            return detail
    return "other_operational"


def install_connection_trace(output, role):
    """Opt-in smoke-only timing, with no DSN, socket address, SQL or payload logging."""
    path = output / f"connections-{role}-{os.getpid()}.jsonl"
    original_connect = psycopg.connect
    original_wait = psycopg.waiting.wait_conn
    current = ContextVar("r14_connect_trace", default=None)
    lock = threading.Lock()
    sequence = 0

    def traced_wait(gen, interval=0.0, timeout=None):
        record = current.get()
        if record is None:
            return original_wait(gen, interval=interval, timeout=timeout)

        def relay():
            try:
                item = next(gen)
                while True:
                    # Only the enum is recorded; never the socket descriptor.
                    direction = {1: "read", 2: "write", 3: "read_write"}.get(
                        int(item[1]), "unknown"
                    )
                    record["last_wait"] = direction
                    record["wait_steps"] += 1
                    ready = yield item
                    if not ready:
                        record["empty_wakes"] += 1
                    item = gen.send(ready)
            except StopIteration as done:
                return done.value

        return original_wait(relay(), interval=interval, timeout=timeout)

    def traced_connect(*args, **kwargs):
        nonlocal sequence
        frame = sys._getframe(1)
        alias = source_alias(frame.f_code.co_filename)
        line = frame.f_lineno
        del frame
        # No stack locals, connection arguments or exception messages retained.
        with lock:
            sequence += 1
            attempt = sequence
        record = {
            "attempt": attempt,
            "role": role,
            "pid": os.getpid(),
            "site": f"{alias}:{line}" if alias else "other",
            "started_at": datetime.now(UTC).isoformat(),
            "wait_steps": 0,
            "empty_wakes": 0,
            "last_wait": None,
        }
        token = current.set(record)
        start = time.monotonic()
        try:
            conn = original_connect(*args, **kwargs)
            record["outcome"] = "connected"
            return conn
        except psycopg.Error as exc:
            record.update(
                outcome="failed", code=database_failure_code(exc), detail=failure_detail(exc)
            )
            raise
        finally:
            record["elapsed_ms"] = round((time.monotonic() - start) * 1000, 2)
            current.reset(token)
            # A diagnostic write must not change a connection outcome. Bound the
            # trace even for a mistakenly prolonged run; retain failures regardless.
            if attempt <= 20000 or record.get("outcome") == "failed":
                try:
                    with lock, path.open("a", encoding="utf-8") as file:
                        file.write(json.dumps(record) + "\n")
                except OSError:
                    pass

    psycopg.connect = traced_connect
    psycopg.waiting.wait_conn = traced_wait

    def restore():
        psycopg.connect = original_connect
        psycopg.waiting.wait_conn = original_wait

    return restore


def postgres_login_probe(dsn):
    started = time.monotonic()
    try:
        with psycopg.connect(dsn, connect_timeout=3):
            result = {"status": "connected"}
    except psycopg.Error as exc:
        result = {"status": failure_detail(exc), "code": database_failure_code(exc)}
    result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return result


def summarize_server_connections(raw, observed_at):
    """Parse only fixed PostgreSQL connection events; never retain raw log lines."""
    prefix = re.compile(
        r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}) UTC \[(\d+)\] (LOG|FATAL):\s+(.*)$"
    )
    stages = {
        "connection received:": "received",
        "connection authenticated:": "authenticated",
        "connection authorized:": "authorized",
        "disconnection:": "disconnected",
        "password authentication failed for user ": "auth_rejected",
        "the database system is starting up": "starting_up",
        "the database system is shutting down": "shutting_down",
    }
    roles = {
        "fixture_admin",
        "autoaxe_market_runtime",
        "autoaxe_market_read",
        "autoaxe_app_runtime",
    }
    counts = Counter()
    role_counts = Counter()
    recent = []
    for line in raw.splitlines():
        match = prefix.fullmatch(line)
        if match is None:
            continue
        stamp, pid, level, message = match.groups()
        stage = next(
            (s for prefix_text, s in stages.items() if message.startswith(prefix_text)), None
        )
        if stage is None:
            continue
        if (level == "FATAL") != (stage in {"auth_rejected", "starting_up", "shutting_down"}):
            continue
        try:
            when = datetime.fromisoformat(stamp).replace(tzinfo=UTC)
        except ValueError:
            continue
        if when > observed_at:
            continue
        counts[stage] += 1
        role = None
        if stage == "authorized":
            candidate = re.match(r"connection authorized: user=([a-z_]+) database=", message)
            role = candidate[1] if candidate and candidate[1] in roles else "other"
            role_counts[role] += 1
        if observed_at - when <= timedelta(seconds=10):
            event = {"utc": when.isoformat(), "backend_pid": int(pid), "stage": stage}
            if role is not None:
                event["role"] = role
            recent.append(event)
    return {
        "observed_at": observed_at.isoformat(),
        "counts_in_tail": dict(counts),
        "authorized_roles_in_tail": dict(role_counts),
        "recent_10s_count": len(recent),
        "recent_10s_events": recent[-80:],
        "recent_10s_truncated": len(recent) > 80,
    }


def server_connection_evidence(container, observed_at):
    # The owned fixture container's logs are inspected in memory only, after
    # the run result is fixed; cap retrieval and never export their raw content.
    try:
        raw = container.logs(stdout=True, stderr=True, tail=10000)
        evidence = summarize_server_connections(raw.decode("utf-8", errors="replace"), observed_at)
        evidence["tail_limit"] = 10000
        return evidence
    except Exception:
        return {"diagnostic": "unavailable"}


def failure_probe_targets(admin, market, *, worker_failure):
    """Known disposable roles only; a supervisor failure need not use either role."""
    if market is not None and (worker_failure or admin is None):
        return {
            "dsn": market,
            "role": "market_runtime",
            "comparison_dsn": admin,
            "comparison_role": "fixture_admin",
        }
    return {
        "dsn": admin,
        "role": "fixture_admin",
        "comparison_dsn": market,
        "comparison_role": "market_runtime",
    }


def connection_failure_probe(
    container,
    db_port,
    dsn,
    *,
    role="unspecified",
    comparison_dsn=None,
    comparison_role="unspecified",
):
    """Post-failure diagnostics on the owned disposable DB, never a collection retry."""
    evidence = {"observed_at": datetime.now(UTC).isoformat()}
    try:
        container.reload()
        state = container.attrs["State"]
        evidence["container_running"] = state.get("Running") is True
        evidence["container_oom_killed"] = state.get("OOMKilled") is True
        count = container.attrs.get("RestartCount")
        if type(count) is int and count >= 0:
            evidence["container_restart_count"] = count
        bindings = container.attrs["NetworkSettings"]["Ports"].get("5432/tcp")
        evidence["binding_matches"] = bindings == [
            {"HostIp": "127.0.0.1", "HostPort": str(db_port)}
        ]
    except Exception:
        evidence["container_inspection"] = "unavailable"
        return evidence

    if evidence["binding_matches"] and evidence["container_running"]:
        started = time.monotonic()
        try:
            with socket.create_connection(("127.0.0.1", db_port), timeout=2):
                evidence["host_tcp"] = "connected"
        except TimeoutError:
            evidence["host_tcp"] = "timeout"
        except ConnectionRefusedError:
            evidence["host_tcp"] = "refused"
        except OSError:
            evidence["host_tcp"] = "socket_error"
        evidence["host_tcp_ms"] = round((time.monotonic() - started) * 1000)
        allowed_roles = {"fixture_admin", "market_runtime"}
        if dsn is not None:
            result = postgres_login_probe(dsn)
            evidence["host_postgres_role"] = role if role in allowed_roles else "unspecified"
            evidence["host_postgres"] = result["status"]
            if "code" in result:
                evidence["host_postgres_code"] = result["code"]
            evidence["host_postgres_ms"] = result["elapsed_ms"]
        if (
            comparison_dsn is not None
            and comparison_role in allowed_roles
            and comparison_role != role
        ):
            evidence["host_postgres_comparison"] = {
                "role": comparison_role,
                **postgres_login_probe(comparison_dsn),
            }

    if evidence["container_running"]:
        started = time.monotonic()
        try:
            result = container.exec_run(
                ["pg_isready", "-q", "-h", "127.0.0.1", "-p", "5432", "-t", "2"],
                stdout=True,
                stderr=True,
            )
            evidence["internal_pg_ready"] = {
                0: "accepting",
                1: "rejecting",
                2: "no_response",
                3: "invalid_probe",
            }.get(result.exit_code, "unavailable")
        except Exception:
            evidence["internal_pg_ready"] = "unavailable"
        evidence["internal_pg_ready_ms"] = round((time.monotonic() - started) * 1000)
    return evidence


def clean_environment():
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    os.environ["AUTOAXE_DISPOSABLE_DB"] = "true"


def clock(dsn):
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        return min(datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0])


def worker(diagnostic):
    """Only receives disposable runtime connection over anonymous stdin."""
    config = json.loads(sys.stdin.readline())
    dsn = config["dsn"]
    diagnostic["stage"] = "verify_role"
    with psycopg.connect(dsn) as conn:
        verify_connection(conn, write=True)
    for line in sys.stdin:
        command = json.loads(line)
        calls = []
        call_times = []
        diagnostic["stage"] = "clock"
        stamp = clock(dsn) - timedelta(milliseconds=100)

        def collect(sid, calls=calls, command=command, stamp=stamp, call_times=call_times):
            require(sid in (FIXTURE, RATIO), "unexpected series")
            # Retry-After uses the DB clock. Record actual request admission
            # time on that same clock, not the conservative source timestamp.
            with psycopg.connect(dsn) as conn:
                admitted = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            call_times.append([sid, admitted.isoformat()])
            calls.append(sid)
            if command["inject"] and sid == FIXTURE:
                raise FetchError(429, "10")
            value = "123.45" if sid == FIXTURE else "1.25"
            point = Candidate(sid, stamp.isoformat(), value, stamp, stamp, stamp)
            return [point, point]

        diagnostic["stage"] = "poll"
        polled = tick(dsn, [FIXTURE, RATIO], collect)

        def pizza(permit, calls=calls, stamp=stamp):
            permit()
            calls.append(PIZZA)
            return {
                "series_id": PIZZA,
                "value": "3",
                "source_event_at": stamp.isoformat(),
                "quality": "manual_review_required",
                "automated_trading_allowed": False,
            }

        diagnostic["stage"] = "pizzint"
        pizza_result = pizzint_poll.poll_once(dsn, pizza)
        diagnostic["stage"] = "scrape_schedule"
        with psycopg.connect(dsn) as conn:
            schedule = scrape_broker.schedule_due(conn, "toss")
        job = None
        diagnostic["stage"] = "scrape_claim"
        with psycopg.connect(dsn) as conn:
            lease = scrape_broker.claim(conn, source="toss", scheduled_only=True)
        if lease:
            diagnostic["stage"] = "scrape_complete"
            calls.append(TOSS)
            job = lease.job_id
            with psycopg.connect(dsn) as conn:
                require(
                    scrape_broker.complete(
                        conn,
                        job,
                        "toss",
                        lease.lease_token,
                        lease.nonce,
                        [
                            {
                                "series_id": TOSS,
                                "value": "4.2",
                                "source_event_at": None,
                                "quality": "manual_review_required",
                                "automated_trading_allowed": False,
                            }
                        ],
                    )
                    == "quarantined",
                    "scrape complete",
                )
        print(
            json.dumps(
                {
                    "worker_pid": os.getpid(),
                    "calls": calls,
                    "call_times": call_times,
                    "poll": polled,
                    "pizza": pizza_result,
                    "schedule": schedule,
                    "job": job,
                }
            ),
            flush=True,
        )


def worker_main():
    diagnostic = {"stage": "startup"}
    try:
        worker(diagnostic)
    except Exception as exc:
        code = database_failure_code(exc) if isinstance(exc, psycopg.Error) else "worker_internal"
        print(
            json.dumps(
                {
                    "worker_error": code,
                    "worker_stage": diagnostic["stage"],
                    "worker_site": failure_site(exc),
                    "worker_detail": failure_detail(exc),
                }
            ),
            flush=True,
        )
        return 1
    return 0


class Worker:
    def __init__(self, dsn, trace_run_id=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("AUTOAXE_")}
        env["PYTHONPATH"] = str(ROOT / "apps/backend/src")
        command = [sys.executable, str(Path(__file__).resolve()), "--worker"]
        if trace_run_id is not None:
            command += ["--trace-connections", "--run-id", trace_run_id]
        self.process = subprocess.Popen(
            command,
            env=env,
            text=True,
            encoding="utf-8",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.messages = queue.Queue()

        def read():
            for line in self.process.stdout:
                self.messages.put(line)
            self.messages.put(None)

        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()
        self.send({"dsn": dsn})

    def send(self, value):
        self.process.stdin.write(json.dumps(value) + "\n")
        self.process.stdin.flush()

    def cycle(self, inject=False):
        try:
            self.send({"inject": inject})
        except BrokenPipeError:
            # An initialization error may already be waiting in stdout.
            pass
        raw = self.messages.get(timeout=30)
        require(raw is not None, "worker exited")
        result = json.loads(raw)
        if "worker_error" in result:
            code = result["worker_error"]
            stage = result.get("worker_stage")
            site = result.get("worker_site")
            detail = result.get("worker_detail")
            require(
                isinstance(code, str)
                and re.fullmatch(
                    r"[0-9A-Z]{5}|winsock_[0-9]{5}|operational|database|worker_internal", code
                )
                and isinstance(stage, str)
                and stage
                in {
                    "startup",
                    "verify_role",
                    "clock",
                    "poll",
                    "pizzint",
                    "scrape_schedule",
                    "scrape_claim",
                    "scrape_complete",
                }
                and isinstance(site, str)
                and re.fullmatch(
                    r"(?:soak|polling|market_worker|pizzint_poll|scrape_broker|market_store|jobs|"
                    r"db_bootstrap|sessions|authorized_dashboard)"
                    r":[1-9][0-9]{0,5}|unknown",
                    site,
                )
                and isinstance(detail, str)
                and detail
                in {
                    "connection_timeout",
                    "connection_refused",
                    "connection_lost",
                    "connection_closed",
                    "receive_failed",
                    "send_failed",
                    "other_operational",
                    "database",
                    "internal",
                },
                "invalid worker error envelope",
            )
            raise SoakFailure(
                f"worker failure stage={stage} code={code} site={site} detail={detail}"
            )
        return result

    def close(self):
        # End the real Python worker through its pipe, not just the Windows
        # virtualenv launcher PID. At a completed cycle there is no work in flight.
        if not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=10)
            raise RuntimeError("worker shutdown deadline") from None
        finally:
            self.process.stdout.close()
            self.reader.join(timeout=5)


def audit(dsn):
    """Versions, identities and outbox equality in one committed snapshot."""
    with psycopg.connect(dsn, connect_timeout=3) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        rows = conn.execute(
            "SELECT series_id,version FROM market.series_versions WHERE series_id=ANY(%s)",
            (list(SERIES),),
        ).fetchall()
        versions = {sid: 0 for sid in SERIES} | dict(rows)
        for table in (
            "market.observations",
            "market.source_events",
            "market.workflow_observation_events",
        ):
            counts = dict(
                conn.execute(
                    f"SELECT series_id,count(*) FROM {table} "
                    "WHERE series_id=ANY(%s) GROUP BY series_id",
                    (list(SERIES),),
                ).fetchall()
            )
            require(all(counts.get(sid, 0) == n for sid, n in versions.items()), "ledger " + table)
        counts = dict(
            conn.execute(
                """SELECT aggregate_id,count(*) FROM ops.outbox
            WHERE event_type='market.observation.recorded' AND aggregate_id=ANY(%s)
            GROUP BY aggregate_id""",
                (list(SERIES),),
            ).fetchall()
        )
        require(all(counts.get(sid, 0) == n for sid, n in versions.items()), "outbox count")
        for sid, n in versions.items():
            require(
                conn.execute(
                    """SELECT count(DISTINCT series_version),COALESCE(min(series_version),0),
                COALESCE(max(series_version),0) FROM market.observations WHERE series_id=%s""",
                    (sid,),
                ).fetchone()
                == (n, 1 if n else 0, n),
                "version continuity",
            )
        jobs = dict(conn.execute("SELECT status,count(*) FROM ops.jobs GROUP BY status").fetchall())
        proofs = conn.execute("SELECT count(*) FROM market.workflow_collection_results").fetchone()[
            0
        ]
        require(proofs == jobs.get("succeeded", 0), "collection proof count")
        require(
            not any(jobs.get(s, 0) for s in ("running", "cancel_requested", "failed")),
            "unexpected terminal or active generic job",
        )
        results, reviews, promotions = conn.execute(
            """SELECT (SELECT count(*) FROM ops.scrape_results),
            (SELECT count(*) FROM ops.scrape_reviews),
            (SELECT count(*) FROM ops.scrape_promotions)"""
        ).fetchone()
        require(results == reviews == promotions == versions[TOSS], "scrape evidence count")
        return {
            "versions": versions,
            "jobs": jobs,
            "proofs": proofs,
            "scrape_promotions": promotions,
        }


def resources(container, admin, pid):
    data = container.stats(stream=False)
    memory = data["memory_stats"]
    with psycopg.connect(admin, connect_timeout=3) as conn:
        db = conn.execute(
            """SELECT sum(pg_database_size(datname)) FROM pg_database WHERE NOT datistemplate"""
        ).fetchone()[0]
        connections, idle_tx, waiting = conn.execute(
            """SELECT count(*) FILTER (WHERE backend_type='client backend'),
            count(*) FILTER (WHERE state='idle in transaction'),
            count(*) FILTER (WHERE wait_event_type='Lock') FROM pg_stat_activity"""
        ).fetchone()
    result = {
        "db_bytes": int(db),
        "connections": connections,
        "idle_tx": idle_tx,
        "lock_waiters": waiting,
        "db_container_memory_bytes": memory.get("usage"),
        "db_container_memory_limit": memory.get("limit"),
        "db_container_cpu_ns": data["cpu_stats"]["cpu_usage"]["total_usage"],
    }
    # Use native OS process counters without adding a production dependency.
    if os.name == "nt":
        raw = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"Get-Process -Id {os.getpid()},{pid} | "
                "Select-Object Id,CPU,WorkingSet64 | ConvertTo-Json -Compress",
            ],
            text=True,
            timeout=10,
        )
        result["processes"] = json.loads(raw)
    else:
        result["processes_ps"] = (
            subprocess.check_output(
                ["ps", "-o", "pid=,time=,rss=", "-p", f"{os.getpid()},{pid}"],
                text=True,
                timeout=10,
            )
            .strip()
            .splitlines()
        )
    require(idle_tx == 0 and waiting == 0, "DB lock or idle transaction at sample")
    require(connections <= 20, "connection budget")
    return result


def run(args):
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", args.run_id), "invalid run ID")
    deadline = datetime.fromisoformat(args.until) if args.until else None
    require(deadline is None or deadline.utcoffset() is not None, "deadline timezone required")
    require(30 <= args.seconds <= 90000, "duration must be 30..90000 seconds")
    require(args.seconds >= 86400 or args.smoke, "short duration requires --smoke")
    require(not args.trace_connections or args.smoke, "connection trace is smoke only")
    require(
        not args.server_connection_evidence or args.smoke,
        "server connection evidence is smoke only",
    )
    require(
        not (args.server_connection_evidence and args.trace_connections),
        "choose one connection diagnostic",
    )
    output = ROOT / ".phase2-soak" / args.run_id
    output.mkdir(parents=True, exist_ok=False)
    state = {
        "run_id": args.run_id,
        "status": "starting",
        "target_seconds": args.seconds,
        "deadline": deadline.isoformat() if deadline else None,
        "smoke": args.smoke,
        "trace_connections": args.trace_connections,
        "server_connection_evidence_enabled": args.server_connection_evidence,
        "scope": list(SERIES),
        "elapsed_seconds": 0,
        "cycles": 0,
        "worker_restarts": 0,
        "db_restarts": 0,
        "samples": 0,
        "sse_probes": 0,
        "calls": {},
        "started_at": None,
        "supervisor_pid": os.getpid(),
        "code_commit": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
    }

    def save():
        state["updated_at"] = datetime.now(UTC).isoformat()
        tmp = output / "status.tmp"
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        for attempt in range(5):
            try:
                tmp.replace(output / "status.json")
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.1)

    def sample(data):
        with (output / "samples.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(data, default=str) + "\n")
        state["samples"] += 1

    clean_environment()
    save()
    container = None
    active = None
    server = None
    thread = None
    server_returned = False
    clock_evidence = None
    sock = None
    client = None
    engine = None
    db_port = None
    admin = None
    market = None
    outcome = "failed"
    restore_trace = None
    try:
        if args.trace_connections:
            restore_trace = install_connection_trace(output, "supervisor")

        def check_code():
            if not args.smoke or args.trace_connections or args.server_connection_evidence:
                require(
                    subprocess.run(
                        ["git", "diff", "--quiet", state["code_commit"], "--", "apps/backend"],
                        cwd=ROOT,
                        timeout=10,
                    ).returncode
                    == 0,
                    "backend changed during soak",
                )

        check_code()
        clock_source, clock_reference = reference_clock()
        require(clock_reference is not None, "clock monitor unsupported reference")
        clock_evidence = SoakClockEvidence(state, clock_source, clock_reference)
        clock_evidence.check("setup_start")
        require(
            not os.getenv("DOCKER_HOST")
            or os.environ["DOCKER_HOST"].startswith(("npipe:", "unix:")),
            "local Docker engine required",
        )
        engine = docker.from_env(timeout=20)
        engine.images.get(IMAGE)  # require the already approved pinned local image
        require(
            not engine.containers.list(
                all=True, filters={"label": "autoaxe.disposable=phase2-r14"}
            ),
            "another R14 container exists",
        )
        secret = secrets.token_urlsafe(32)
        # Docker Desktop may reassign an automatically allocated host port on
        # restart. Reserve a candidate explicitly; a bind race fails closed.
        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            db_port = port_probe.getsockname()[1]
        container = engine.containers.create(
            IMAGE,
            **(
                {
                    "command": [
                        "postgres",
                        "-c",
                        "log_connections=on",
                        "-c",
                        "log_disconnections=on",
                        "-c",
                        "log_timezone=UTC",
                        "-c",
                        "log_line_prefix=%m [%p] ",
                    ]
                }
                if args.server_connection_evidence
                else {}
            ),
            name="autoaxe-r14-" + args.run_id,
            labels={"autoaxe.disposable": "phase2-r14", "autoaxe.soak.run": args.run_id},
            environment={
                "POSTGRES_USER": "fixture_admin",
                "POSTGRES_PASSWORD": secret,
                "POSTGRES_DB": "postgres",
            },
            ports={"5432/tcp": ("127.0.0.1", db_port)},
            mem_limit="768m",
            nano_cpus=1_000_000_000,
            pids_limit=128,
        )
        state["container_id"] = container.id
        save()
        container.start()
        container.reload()
        binding = container.attrs["NetworkSettings"]["Ports"]["5432/tcp"][0]
        require(
            binding["HostIp"] == "127.0.0.1" and int(binding["HostPort"]) == db_port,
            "DB not bound to expected loopback port",
        )
        opts = {"host": "127.0.0.1", "port": binding["HostPort"], "connect_timeout": 3}
        admin = psycopg.conninfo.make_conninfo(
            **opts, dbname="postgres", user="fixture_admin", password=secret
        )

        def ready():
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                try:
                    with psycopg.connect(admin) as conn:
                        require(conn.execute("SELECT 1").fetchone() == (1,), "DB ready")
                    return
                except psycopg.OperationalError:
                    time.sleep(1)
            raise RuntimeError("disposable DB did not become ready")

        ready()
        clock_evidence.check("database_ready")
        passwords = provision(admin, ROOT / "apps/backend/alembic.ini")
        clock_evidence.check("database_provisioned")

        def dsn(db, suffix="runtime"):
            role = db + "_" + suffix
            return psycopg.conninfo.make_conninfo(
                **opts, dbname=db, user=role, password=passwords[role]
            )

        market, app = dsn("autoaxe_market"), dsn("autoaxe_app")
        with psycopg.connect(admin, dbname="autoaxe_market") as conn:
            for source in ("binance_futures", "pizzint", "toss"):
                set_permission(
                    conn,
                    source,
                    approved=True,
                    fetch=True,
                    storage=True,
                    evidence="isolated R14 synthetic soak only",
                )
            version = conn.execute(
                "SELECT permission_version FROM catalog.source_registry WHERE source_id='toss'"
            ).fetchone()[0]
            conn.execute(
                """INSERT INTO ops.scrape_adapter_grants
                (source_id,permission_version,adapter_version,schema_version,
                 mapping_versions,interval_seconds,evidence_ref)
                VALUES ('toss',%s,1,1,%s,900,'synthetic soak only')""",
                (version, Jsonb({TOSS: catalog()[TOSS].mapping_version})),
            )
        issuer = "https://idp.example.test/realms/fixture"
        owner = issuer + "|r14-owner"
        os.environ.update(
            AUTOAXE_OWNER_SUBJECT_REF=owner,
            AUTOAXE_APP_RUNTIME_DSN=app,
            AUTOAXE_MARKET_READ_DSN=dsn("autoaxe_market", "read"),
        )
        with psycopg.connect(admin, dbname="autoaxe_app") as conn:
            conn.execute(
                "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
                "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
                (owner,),
            )

        def new_session(old=None):
            with psycopg.connect(app) as conn:
                if old:
                    revoke(conn, old)
                return create_session(conn, owner, issuer, datetime.now(UTC) + timedelta(hours=11))[
                    0
                ]

        sid = new_session()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        os.environ["AUTOAXE_PUBLIC_ORIGIN"] = origin.replace("http:", "https:", 1)
        server = DiagnosticServer(
            uvicorn.Config(
                create_app(),
                log_level="error",
                access_log=False,
                lifespan="off",
                timeout_graceful_shutdown=3,
            )
        )

        def run_server():
            nonlocal server_returned
            try:
                server.run(sockets=[sock])
            except BaseException:
                # The final evidence records failure without leaking exception text.
                return
            server_returned = True

        thread = threading.Thread(target=run_server, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.1)
        require(server.started, "API startup")
        client = httpx.Client(
            base_url=origin, trust_env=False, timeout=10, cookies={"__Host-autoaxe-sid": sid}
        )
        require(
            httpx.get(origin + PATH + "snapshot", trust_env=False, timeout=5).status_code == 401,
            "anonymous snapshot must fail",
        )
        active = Worker(market, args.run_id if args.trace_connections else None)
        calls = Counter()
        started = time.monotonic()
        last_cycle = started
        last_wall = datetime.now(UTC)
        duration = (deadline - last_wall).total_seconds() if deadline else args.seconds
        require(30 <= duration <= 90000, "deadline outside bounded duration")
        require(args.smoke or not deadline or duration >= 3600, "deadline run requires one hour")
        state["target_seconds"] = duration
        if deadline and not args.smoke:
            state["minimum_samples"] = math.floor(duration / SAMPLE_PERIOD * 0.9)
            state["minimum_source_calls"] = {
                RATIO: math.floor(duration / CADENCE[RATIO] * 0.9),
                PIZZA: math.floor(duration / 300 * 0.9),
                TOSS: math.floor(duration / 900 * 0.9),
            }
        last_sample = started - SAMPLE_PERIOD
        last_session = started
        restarted = False
        db_restarted = False
        injected = False
        cooldown = None
        last_calls = {}
        clock_evidence.check("workload_start")
        state.update(status="running", started_at=datetime.now(UTC).isoformat())
        save()
        while True:
            now = time.monotonic()
            elapsed = now - started
            require(now - last_cycle <= MAX_GAP, "sample gap exceeds continuity budget")
            wall = datetime.now(UTC)
            require(
                0 <= (wall - last_wall).total_seconds() <= MAX_GAP,
                "wall clock discontinuity exceeds continuity budget",
            )
            last_wall = wall
            if (output / "STOP").exists():
                outcome = "stopped"
                break
            clock_evidence.check("cycle")
            if (deadline and wall >= deadline) or (not deadline and elapsed >= duration):
                outcome = (
                    "smoke_passed"
                    if args.smoke
                    else "deadline_passed"
                    if deadline
                    else "soak_passed"
                )
                break
            last_cycle = now
            # One controlled worker restart and one DB server restart, both
            # only at completed-cycle boundaries. R13 covers in-flight kills.
            if not restarted and elapsed >= duration / 3:
                check_code()
                active.close()
                active = Worker(market, args.run_id if args.trace_connections else None)
                state["worker_restarts"] += 1
                restarted = True
            if not db_restarted and elapsed >= duration * 2 / 3:
                before = audit(market)
                container.restart(timeout=5)
                container.reload()
                require(
                    container.attrs["NetworkSettings"]["Ports"]["5432/tcp"][0] == binding,
                    "DB binding changed on restart",
                )
                ready()
                require(audit(market) == before, "DB restart changed ledger")
                state["db_restarts"] += 1
                db_restarted = True
            if now - last_session >= 10 * 3600:
                sid = new_session(sid)
                client.cookies.set("__Host-autoaxe-sid", sid)
                last_session = now
            inject = not injected and elapsed >= 10
            result = active.cycle(inject=inject)
            if inject and FIXTURE in result["calls"]:
                injected = True
                with psycopg.connect(market) as conn:
                    cooldown = conn.execute(
                        "SELECT retry_at FROM ops.poll_circuits WHERE source_id='fixture'"
                    ).fetchone()[0]
                state["cooldown_until_db"] = cooldown.isoformat()
            elif cooldown and FIXTURE in result["calls"]:
                actual = next(
                    datetime.fromisoformat(stamp)
                    for series, stamp in result["call_times"]
                    if series == FIXTURE
                )
                state["cooldown_recovery_db"] = actual.isoformat()
                state["cooldown_recovery_margin_seconds"] = (actual - cooldown).total_seconds()
                require(actual >= cooldown, "retry before durable cooldown")
                state["cooldown_recovered"] = True
                cooldown = None
            if result["job"]:
                with psycopg.connect(market) as conn:
                    digest, submitted = conn.execute(
                        "SELECT result_hash,submitted_at FROM ops.scrape_results WHERE job_id=%s",
                        (result["job"],),
                    ).fetchone()
                for _ in range(50):
                    if datetime.now(UTC) >= submitted:
                        break
                    time.sleep(0.1)
                require(datetime.now(UTC) >= submitted, "review clock skew")
                with psycopg.connect(admin, dbname="autoaxe_market") as conn:
                    conn.execute(
                        """INSERT INTO ops.scrape_reviews
                        (job_id,result_hash,decision,reviewer_ref,evidence_ref,units,reviewed_at)
                        VALUES (%s,%s,'checked','fixture reviewer','synthetic only',%s,%s)""",
                        (result["job"], digest, Jsonb({TOSS: "percent"}), submitted),
                    )
                with psycopg.connect(market) as conn:
                    require(
                        scrape_broker.promote_reviewed(conn, result["job"]) == "promoted",
                        "promotion",
                    )
                    require(
                        scrape_broker.promote_reviewed(conn, result["job"]) == "duplicate",
                        "promotion duplicate",
                    )
            # Check persisted reservation times, not parent wall-clock estimates.
            with psycopg.connect(market) as conn:
                for item in result["calls"]:
                    if item == TOSS:
                        observed = conn.execute(
                            "SELECT last_scheduled_at FROM ops.scrape_schedule "
                            "WHERE source_id='toss'"
                        ).fetchone()[0]
                        interval = 900
                    else:
                        observed = conn.execute(
                            "SELECT last_enqueued_at FROM ops.poll_slots WHERE series_id=%s",
                            (item,),
                        ).fetchone()[0]
                        interval = 300 if item == PIZZA else CADENCE[item]
                    if item != FIXTURE and item in last_calls:
                        require(
                            (observed - last_calls[item]).total_seconds() >= interval,
                            "early source reservation",
                        )
                    last_calls[item] = observed
                    calls[item] += 1
            state["cycles"] += 1
            state["calls"] = dict(calls)
            state["elapsed_seconds"] = round(time.monotonic() - started, 2)
            if now - last_sample >= (15 if args.smoke else SAMPLE_PERIOD):
                check_code()
                ledger = audit(market)
                latency_start = time.monotonic()
                with client.stream("GET", PATH + "stream") as response:
                    require(response.status_code == 200, "SSE authorization")
                    lines = response.iter_lines()
                    require(next(lines) == "event: ready", "SSE ready")
                    ready_ms = round((time.monotonic() - latency_start) * 1000, 1)
                    rest_start = time.monotonic()
                    snapshot = client.get(PATH + "snapshot")
                    rest_ms = round((time.monotonic() - rest_start) * 1000, 1)
                    require(snapshot.status_code == 200, "snapshot")
                    body = snapshot.json()["meta"]["versions"]
                    # A host/DB clock discrepancy cannot manufacture a visible value.
                    require(
                        all(body[s] == ledger["versions"][s] for s in (RATIO, PIZZA, TOSS)),
                        "snapshot version mismatch",
                    )
                    # A newly committed row may still be beyond the snapshot's
                    # PIT cutoff if the host clock leads the database. Only
                    # permit a bounded, explicitly evidenced visibility wait.
                    expected = {RATIO, PIZZA, TOSS}
                    points = {p["series_id"]: p for p in snapshot.json()["data"]}
                    require(expected <= points.keys(), "snapshot missing authorized series")
                    missing = sorted(s for s in expected if points[s]["value"] is None)
                    if missing:
                        cutoff = datetime.fromisoformat(snapshot.json()["meta"]["as_of"])
                        with psycopg.connect(market) as conn:
                            rows = conn.execute(
                                """SELECT o.series_id,o.series_version,o.available_at,o.ingested_at
                                FROM market.latest_observations l JOIN market.observations o
                                ON o.partition_at=l.partition_at
                                AND o.observation_id=l.observation_id
                                WHERE l.series_id=ANY(%s)""",
                                (missing,),
                            ).fetchall()
                        evidence = [
                            {
                                "series_id": s,
                                "version": v,
                                "available_at": a.isoformat(),
                                "ingested_at": i.isoformat(),
                                "snapshot_as_of": cutoff.isoformat(),
                                "visibility_delay_seconds": (max(a, i) - cutoff).total_seconds(),
                            }
                            for s, v, a, i in rows
                        ]
                        with (output / "visibility.jsonl").open("a", encoding="utf-8") as file:
                            file.write(json.dumps(evidence) + "\n")
                        require(
                            len(rows) == len(missing)
                            and all(
                                v == ledger["versions"][s]
                                and 0 < (max(a, i) - cutoff).total_seconds() <= 5
                                for s, v, a, i in rows
                            ),
                            "snapshot missing committed value without bounded PIT evidence",
                        )
                        visibility_start = time.monotonic()
                        while time.monotonic() - visibility_start < 5:
                            time.sleep(0.2)
                            retry = client.get(PATH + "snapshot")
                            require(retry.status_code == 200, "snapshot visibility retry")
                            data = retry.json()
                            require(
                                all(
                                    data["meta"]["versions"][s] == ledger["versions"][s]
                                    for s in expected
                                ),
                                "snapshot visibility version mismatch",
                            )
                            points = {p["series_id"]: p for p in data["data"]}
                            if all(
                                s in points and points[s]["value"] is not None for s in expected
                            ):
                                state["pit_visibility_waits"] = (
                                    state.get("pit_visibility_waits", 0) + 1
                                )
                                break
                        else:
                            raise SoakFailure("snapshot PIT visibility timeout")
                    for line in lines:
                        require(time.monotonic() - latency_start < 12, "SSE heartbeat deadline")
                        if line == "event: resync":
                            payload = next(lines, "")
                            state["sse_resync_reason"] = sse_reason(payload)
                            save()
                            raise SoakFailure("unexpected SSE resync")
                        if line == "event: heartbeat":
                            break
                    else:
                        raise SoakFailure("SSE ended before heartbeat")
                state["sse_probes"] += 1
                sample(
                    {
                        "utc": datetime.now(UTC).isoformat(),
                        "elapsed_seconds": state["elapsed_seconds"],
                        "ledger": ledger,
                        "resources": resources(container, admin, result["worker_pid"]),
                        "sse_ready_ms": ready_ms,
                        "rest_ms": rest_ms,
                        "calls": dict(calls),
                        "worker_restarts": state["worker_restarts"],
                        "db_restarts": state["db_restarts"],
                    }
                )
                last_sample = now
            save()
            sleep = max(0, PERIOD - (time.monotonic() - now))
            if deadline:
                sleep = min(sleep, max(0, (deadline - datetime.now(UTC)).total_seconds()))
            time.sleep(sleep)
        if outcome in ("smoke_passed", "soak_passed", "deadline_passed"):
            check_code()
            final = audit(market)
            require(injected and state.get("cooldown_recovered"), "missing cooldown recovery")
            require(restarted and db_restarted and state["sse_probes"] >= 2, "missing fault/probe")
            require(all(final["versions"][s] > 0 for s in SERIES), "missing source observations")
            require(final["jobs"].get("queued", 0) == 0, "unfinished generic jobs")
            for s in (RATIO, PIZZA, TOSS):
                require(final["versions"][s] == calls[s], "source count vs calls")
            require(
                final["versions"][FIXTURE] == calls[FIXTURE] - 1,
                "fixture count vs calls and injected failure",
            )
            # Preserve the verified audit separately even if an elapsed-time gate fails.
            state["pre_acceptance_ledger"] = final
            state["acceptance_monotonic_seconds"] = round(time.monotonic() - started, 6)
            state["acceptance_utc_seconds"] = (
                datetime.now(UTC) - datetime.fromisoformat(state["started_at"])
            ).total_seconds()
            clock_evidence.check("pre_acceptance")
            if outcome == "deadline_passed":
                require(time.monotonic() - started >= duration - 2, "deadline monotonic gate")
                require(
                    state["samples"] >= state["minimum_samples"], "insufficient deadline samples"
                )
                require(
                    all(calls[s] >= n for s, n in state["minimum_source_calls"].items()),
                    "insufficient deadline cadence coverage",
                )
            elif not args.smoke:
                require(time.monotonic() - started >= 86400, "24-hour wall-time gate")
                require(
                    (
                        datetime.now(UTC) - datetime.fromisoformat(state["started_at"])
                    ).total_seconds()
                    >= 86400,
                    "24-hour UTC gate",
                )
                require(state["samples"] >= 1400, "insufficient continuity samples")
                require(
                    calls[RATIO] >= 270 and calls[PIZZA] >= 270 and calls[TOSS] >= 90,
                    "insufficient real cadence coverage",
                )
            state["elapsed_seconds"] = round(time.monotonic() - started, 2)
    except (Exception, KeyboardInterrupt) as exc:
        failure_observed_at = datetime.now(UTC)
        # Never persist exception text containing a DSN, provider response or token.
        state["error"] = type(exc).__name__
        if isinstance(exc, SoakFailure):
            state["failure_stage"] = str(exc)
        elif isinstance(exc, psycopg.Error):
            state["database_failure_code"] = database_failure_code(exc)
            state["database_failure_site"] = failure_site(exc)
            state["database_failure_detail"] = failure_detail(exc)
        outcome = "failed"
        if container is not None and args.server_connection_evidence:
            state["server_connection_evidence"] = server_connection_evidence(
                container, failure_observed_at
            )
        if (
            container is not None
            and db_port is not None
            and (
                isinstance(exc, psycopg.Error)
                or (isinstance(exc, SoakFailure) and str(exc).startswith("worker failure stage="))
            )
        ):
            # Retain original failure; a subsequent successful probe does not
            # turn the run into a pass or prove the connection was healthy earlier.
            try:
                state["connection_failure_probe"] = connection_failure_probe(
                    container,
                    db_port,
                    **failure_probe_targets(
                        admin, market, worker_failure=isinstance(exc, SoakFailure)
                    ),
                )
            except Exception:
                state["connection_failure_probe"] = {"diagnostic": "unavailable"}
    finally:
        if (
            container is not None
            and args.server_connection_evidence
            and "server_connection_evidence" not in state
        ):
            state["server_connection_evidence"] = server_connection_evidence(
                container, datetime.now(UTC)
            )
        cleanup_errors = []
        for name, action in (
            ("worker", lambda: active.close() if active else None),
            ("client", lambda: client.close() if client else None),
            ("api", lambda: setattr(server, "should_exit", True) if server else None),
            ("thread", lambda: thread.join(timeout=10) if thread else None),
            ("socket", lambda: sock.close() if sock else None),
        ):
            try:
                action()
            except Exception:
                cleanup_errors.append(name)
        if thread and thread.is_alive():
            cleanup_errors.append("api_alive")
        if server is not None and thread is not None and admin is not None:
            try:
                report = shutdown_resources(server, thread, server_returned, admin)
                state["shutdown_evidence"] = report
                if not report["clean_shutdown"]:
                    cleanup_errors.append("api_graceful_shutdown")
                if not report["resources_returned"]:
                    cleanup_errors.append("runtime_resources")
            except Exception:
                cleanup_errors.append("runtime_cleanup_evidence")
        elif outcome in ("smoke_passed", "soak_passed", "deadline_passed"):
            cleanup_errors.append("runtime_cleanup_missing")
        for name, action in (
            ("database", lambda: container.remove(force=True, v=True) if container else None),
            ("docker", lambda: engine.close() if engine else None),
        ):
            try:
                action()
            except Exception:
                cleanup_errors.append(name)
        if clock_evidence is not None:
            try:
                clock_evidence.check("cleanup_complete")
            except SoakFailure:
                cleanup_errors.append("clock_cleanup")
        finalize_cleanup(state, outcome, cleanup_errors)
        save()
        if restore_trace is not None:
            restore_trace()
    print(json.dumps(state), flush=True)
    return (
        0 if state["status"] in ("smoke_passed", "soak_passed", "deadline_passed", "stopped") else 1
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--run-id")
    parser.add_argument("--seconds", type=int, default=86400)
    parser.add_argument("--until", help="ISO-8601 deadline with timezone; shortened acceptance")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--trace-connections", action="store_true")
    parser.add_argument("--server-connection-evidence", action="store_true")
    options = parser.parse_args()
    if options.worker:
        clean_environment()
        if options.trace_connections:
            require(
                isinstance(options.run_id, str)
                and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", options.run_id),
                "invalid trace run ID",
            )
            output = ROOT / ".phase2-soak" / options.run_id
            require(output.is_dir(), "trace run directory missing")
            restore = install_connection_trace(output, "worker")
            try:
                sys.exit(worker_main())
            finally:
                restore()
        sys.exit(worker_main())
    else:
        parser.error("--run-id required") if not options.run_id else sys.exit(run(options))
