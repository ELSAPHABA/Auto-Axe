"""Standalone Linux-only disposable HTTP/SSE direct-vs-pool benchmark.

Host: set AUTOAXE_R15_LINUX_POOL=1 and run this file with Python. Only local
images are used. Two fresh databases, same source/migrations and workload.
Default mode preserves the test-only prototype (NOT psycopg_pool). Explicit
--official uses the real application lifespan and official BffPool at max4.
--profile additionally instruments the same workload in direct/max4/max2 order.
--balanced repeats the official comparison in ABBA order, without stage
profiling, with a fail-closed independent clock guard in every arm, unique
fresh fixtures and numbered, complete aggregate output per arm.
--balanced-profile uses the same ABBA isolation and clock guard with stage
and resource profiling, fixed realized work and measured cadence overruns.
It is a separate diagnostic, never the uninstrumented acceptance run.
--guard-profile compares the existing and exact fixed SET LOCAL batch guard
at identical max4, ABBA fixed work. No production setting is introduced.
The older local runner image uses a hash-verified locked pure-Python wheel on
its read-only PYTHONPATH; neither mode is a fresh production image build.
"""

import asyncio
import hashlib
import json
import math
import os
import queue
import secrets
import subprocess
import sys
import time
import tomllib
from collections import Counter, defaultdict
from contextlib import AsyncExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock

IMAGE = "sha256:28f003ca4960f6be95baf4f57a3d161e8fbc7f78e1e59c58fb9f0983e7686faa"
PG = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
ROOT = Path(__file__).resolve().parents[1]
SERIES = ("VIX", "UST_10Y", "UST_3M_PAR_YIELD")
ROLES = ("autoaxe_app_runtime", "autoaxe_market_read", "autoaxe_market_runtime")
PATH = "/api/v1/dashboard/authorized/"
METADATA = {"schema_version": 1, "mode": "market_read"}
SEED = 420
DURATION = 60
POOL_LIMIT = 8
WHEEL = Path(".venv/r15-pool-fixture/psycopg_pool-3.3.4-py3-none-any.whl")
EMIT_LOCK = Lock()
GUARD_ORDER = ("baseline", "batch", "batch", "baseline")
BALANCED_ORDER = ("direct", "pooled", "pooled", "direct")
BFF_ROLES = ("identity", "market_read")


def emit(label, value):
    with EMIT_LOCK:
        print(label + " " + json.dumps(value, sort_keys=True), flush=True)


def docker(*args, **kwargs):
    return subprocess.run(
        ["docker", *args], check=True, timeout=kwargs.pop("timeout", 30), **kwargs
    )


def verify_balanced_clock_output(
    stdout, arm, index, *, profiled=False, guard_compare=False, inventory=False
):
    prefix = "R15_POOL_CLOCK "
    reports = [
        json.loads(line[len(prefix) :]) for line in stdout.splitlines() if line.startswith(prefix)
    ]
    assert len(reports) == 1, "balanced arm must emit exactly one final clock report"
    report = reports[0]
    assert report["arm"] == arm and report["index"] == index
    assert report["status"] == "relative_clock_passed"
    assert report["absolute_utc_verified"] is False and report["failure"] is None
    assert report["rate_windows"] >= 1 and report["workload"] is not None
    assert not any(line.startswith("R15_POOL_CLOCK_FAULT ") for line in stdout.splitlines())
    prefix = "R15_POOL_RESULT "
    results = [
        json.loads(line[len(prefix) :]) for line in stdout.splitlines() if line.startswith(prefix)
    ]
    assert len(results) == 1 and results[0]["passed"] is True
    assert results[0]["arm"] == arm and results[0]["mode"] == (
        "inventory-profile"
        if inventory
        else "guard-profile"
        if guard_compare
        else "balanced-profile"
        if profiled
        else "official"
    )
    if profiled:
        from r15_linux_pool_profile import verify_equal_work

        verify_equal_work(results[0])
    if guard_compare:
        from r15_linux_guard_profile import verify_guard_arm

        verify_guard_arm(results[0], arm, index)
    if inventory:
        from r15_pool_inventory import verify_inventory

        verify_inventory(results[0])
    return results[0]


def run_balanced_worker(
    *args, arm, index, profiled=False, guard_compare=False, inventory=False, **kwargs
):
    # Preserve complete numeric output, including a first fault emitted before
    # a potentially slow cleanup. subprocess supplies partial bytes on timeout.
    def relay(value, stream):
        if value:
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="replace")
            print(value, end="" if value.endswith("\n") else "\n", file=stream, flush=True)

    try:
        result = docker(*args, capture_output=True, encoding="utf-8", errors="replace", **kwargs)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        relay(exc.stdout, sys.stdout)
        relay(exc.stderr, sys.stderr)
        raise
    relay(result.stdout, sys.stdout)
    relay(result.stderr, sys.stderr)
    return verify_balanced_clock_output(
        result.stdout,
        arm,
        index,
        profiled=profiled,
        guard_compare=guard_compare,
        inventory=inventory,
    )


def verified_wheel():
    # The runner image predates the new dependency. Require the exact locked
    # wheel staged in an ignored local fixture directory; no runner downloads.
    with (ROOT / "uv.lock").open("rb") as stream:
        lock = tomllib.load(stream)
    package = next(p for p in lock["package"] if p["name"] == "psycopg-pool")
    assert package["version"] == "3.3.4"
    wheel = next(w for w in package["wheels"] if w["url"].endswith(WHEEL.name))
    path = ROOT / WHEEL
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    assert wheel["hash"] == "sha256:" + digest and wheel["size"] == len(data)
    return {"version": package["version"], "sha256": digest, "bytes": len(data)}


def compare_balanced_arms(results):
    """Evaluate the existing two matched-pair gates, not operational approval.

    The worker's functional pass and clock report are necessary but insufficient.
    Keep both pairs even when one fails; never average a failed pair away.
    """
    issues = []
    pairs = []
    metrics = []
    arm_valid = []

    def count(value):
        if type(value) is not int or value < 0:
            raise ValueError("invalid count")
        return value

    def positive(value):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("invalid measurement")
        return value

    if len(results) != len(BALANCED_ORDER):
        issues.append("incomplete_abba")
    else:
        for index, (result, mode) in enumerate(zip(results, BALANCED_ORDER, strict=True), 1):
            prefix = f"arm_{index}:"
            issue_count = len(issues)
            try:
                if (
                    result["arm"] != mode
                    or result["mode"] != "official"
                    or result["passed"] is not True
                    or result["target_seconds"] != DURATION
                ):
                    raise ValueError("wrong arm or mode")
                lanes = ("http.snapshot", "http.history")
                work = {lane: count(result["timings"][lane]["n"]) for lane in lanes}
                p95 = {lane: positive(result["timings"][lane]["p95_ms"]) for lane in lanes}
                seconds = positive(result["workload_seconds"])
                throughput = positive(result["rest_per_second"])
                if not math.isclose(throughput, sum(work.values()) / seconds, rel_tol=1e-9):
                    raise ValueError("inconsistent throughput")
                if (
                    set(work.values()) != {240}
                    or {k: count(v) for k, v in result["commits"].items()}
                    != dict.fromkeys(SERIES, 24)
                    or {k: count(v) for k, v in result["heads"].items()}
                    != dict.fromkeys(SERIES, SEED + 24)
                    or count(result["rollbacks"]) != 15
                    or count(result["invalidations"]) != 576
                    or len(result["heartbeats"]) != 8
                    or any(count(n) < 3 for n in result["heartbeats"])
                ):
                    issues.append(prefix + "unequal_or_incomplete_work")
                if (
                    result["role_transaction_revocation_checks"] is not True
                    or result["official_lifespan_closed"] is not True
                    or count(result["returned_permits"]) != 8
                    or count(result["runtime_sessions_after_close"]) != 0
                    or set(result["connect_revoke_only"]) != set(BFF_ROLES)
                ):
                    issues.append(prefix + "authority_or_cleanup_failed")
                shutdown = result["strict_shutdown"]
                if (
                    shutdown["schema_version"] != 1
                    or shutdown["strict"] is not True
                    or shutdown["wait_status"] != "completed"
                    or shutdown["serve_task_completed"] is not True
                    or shutdown["force_exit"] is not False
                    or shutdown["clean_shutdown"] is not True
                    or count(shutdown["connections"]) != 0
                    or count(shutdown["tasks"]) != 0
                    or not shutdown["asyncio_active"]
                    or any(n is not None and count(n) != 0 for n in shutdown["asyncio_active"])
                ):
                    issues.append(prefix + "strict_shutdown_failed")
                for proof in result["connect_revoke_only"].values():
                    if (
                        proof["fresh_connect_denied"] is not True
                        or proof["retained_sql_works"] is not True
                        or proof["sse_terminal_resync_eof"] is not True
                        or proof["rest_statuses"] != {"snapshot": 503, "market/VIX": 503}
                        or proof["recovered_snapshot"] != 200
                    ):
                        issues.append(prefix + "authority_or_cleanup_failed")
                        break
                direct = result["direct_physical_attempts"]
                stats = result["official_workload_stats_including_startup"]
                if count(direct["writer"]) != 72:
                    issues.append(prefix + "writer_work_mismatch")
                if mode == "direct":
                    if stats:
                        raise ValueError("direct arm uses pool")
                    physical = sum(count(direct[role]) for role in BFF_ROLES)
                    positive(physical)
                else:
                    if set(stats) != set(BFF_ROLES):
                        raise ValueError("missing pool role")
                    physical = 0
                    for role in BFF_ROLES:
                        entry = stats[role]
                        if (
                            entry["pool_min"] != 1
                            or entry["pool_max"] != 4
                            or count(entry.get("connections_errors", 0))
                            or count(entry.get("returns_bad", 0))
                            or count(direct.get(role, 0))
                        ):
                            issues.append(prefix + "pool_contract_failed")
                        n = count(entry["connections_num"])
                        positive(n)
                        physical += n
                metrics.append({"physical": physical, "p95": p95, "throughput": throughput})
            except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
                issues.append(prefix + "invalid_or_missing_metrics")
                metrics.append(None)
            arm_valid.append(len(issues) == issue_count)
        for a, b in ((0, 1), (3, 2)):
            direct, pool = metrics[a], metrics[b]
            pair = {
                "direct_index": a + 1,
                "pooled_index": b + 1,
                "arm_evidence_valid": arm_valid[a] and arm_valid[b],
                "passed": False,
            }
            if direct is not None and pool is not None:
                churn = 100 * (1 - pool["physical"] / direct["physical"])
                p95 = {k: 100 * (pool["p95"][k] / v - 1) for k, v in direct["p95"].items()}
                throughput = 100 * (pool["throughput"] / direct["throughput"] - 1)
                # Compare original values, not rounded percentage reports.
                passed = (
                    pool["physical"] * 5 <= direct["physical"]
                    and all(pool["p95"][k] * 10 <= v * 11 for k, v in direct["p95"].items())
                    and pool["throughput"] * 10 >= direct["throughput"] * 9
                )
                pair.update(
                    bff_churn_reduction_percent=churn,
                    p95_change_percent=p95,
                    throughput_change_percent=throughput,
                    numeric_thresholds_met=passed,
                    passed=passed and pair["arm_evidence_valid"],
                )
            if not pair["passed"]:
                issues.append(f"pair_{a + 1}_{b + 1}:performance_not_met")
            pairs.append(pair)
    return {
        "status": "NOT_MET" if issues else "REVIEW_REQUIRED",
        "issues": issues,
        "pairs": pairs,
        "acceptance_verified": False,
        "absolute_utc_verified": False,
    }


def host(
    official=False,
    profile=False,
    balanced=False,
    balanced_profile=False,
    guard_compare=False,
    inventory=False,
):
    assert not balanced or (official and not profile)
    assert not balanced_profile or balanced
    assert not guard_compare or balanced_profile
    assert not inventory or (balanced_profile and not guard_compare)
    # Fail closed on missing local images. Never pull, install or build.
    for image in (IMAGE, PG):
        docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}} {{.Architecture}}")
    emit("R15_POOL_WHEEL", verified_wheel())
    emit(
        "R15_POOL_MODE",
        {
            "mode": "inventory-profile"
            if inventory
            else "guard-profile"
            if guard_compare
            else "balanced-profile"
            if balanced_profile
            else "balanced"
            if balanced
            else "profile"
            if profile
            else "official"
            if official
            else "prototype"
        },
    )
    tag = "r15-pool-" + secrets.token_hex(5)
    network = tag + "-net"
    docker("network", "create", "--internal", network)
    try:
        internal = docker(
            "network",
            "inspect",
            network,
            "--format",
            "{{.Internal}}",
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert internal == "true"
        arms = (
            ("pooled",)
            if inventory
            else GUARD_ORDER
            if guard_compare
            else BALANCED_ORDER
            if balanced
            else ("direct", "max4", "max2")
            if profile
            else ("direct", "pooled")
        )
        guard_results = []
        balanced_results = []
        for index, arm in enumerate(arms, 1):
            suffix = f"-{index}-{arm}" if balanced else "-" + arm
            pg_name = tag + suffix + "-pg"
            runner = tag + suffix + "-runner"
            env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(32)}
            emit(
                "R15_POOL_ARM_START",
                {"arm": arm, "index": index, "pg": pg_name, "network": network},
            )
            try:
                docker(
                    "run",
                    "-d",
                    "--pull",
                    "never",
                    "--name",
                    pg_name,
                    "--network",
                    network,
                    "--network-alias",
                    "fixture-pg",
                    "-e",
                    "POSTGRES_PASSWORD",
                    "-e",
                    "POSTGRES_USER=fixture_admin",
                    "-e",
                    "POSTGRES_DB=postgres",
                    PG,
                    env=env,
                )
                deadline = time.monotonic() + 45
                while True:
                    ready = subprocess.run(
                        [
                            "docker",
                            "exec",
                            pg_name,
                            "pg_isready",
                            "-h",
                            "127.0.0.1",
                            "-U",
                            "fixture_admin",
                            "-d",
                            "postgres",
                        ],
                        capture_output=True,
                        timeout=5,
                    )
                    if ready.returncode == 0:
                        break
                    assert time.monotonic() < deadline, "PG startup deadline"
                    time.sleep(0.5)
                assert docker("port", pg_name, capture_output=True, text=True).stdout.strip() == ""
                runner_args = (
                    "run",
                    "--rm",
                    "--pull",
                    "never",
                    "--name",
                    runner,
                    "--network",
                    network,
                    "--mount",
                    f"type=bind,source={ROOT},target=/fixture/backend,readonly",
                    "-e",
                    f"PYTHONPATH=/fixture/backend/src:/fixture/backend/{WHEEL.as_posix()}",
                    "-e",
                    "PYTHONDONTWRITEBYTECODE=1",
                    "-e",
                    "POSTGRES_PASSWORD",
                    "-e",
                    "AUTOAXE_R15_LINUX_POOL=1",
                    *(["-e", f"AUTOAXE_R15_BALANCED_INDEX={index}"] if balanced else []),
                    "--entrypoint",
                    "/app/.venv/bin/python",
                    IMAGE,
                    "/fixture/backend/tests/r15_linux_pool_benchmark.py",
                    "--worker",
                    arm,
                    *(
                        ["--inventory-profile-worker"]
                        if inventory
                        else ["--guard-profile-worker"]
                        if guard_compare
                        else ["--balanced-profile-worker"]
                        if balanced_profile
                        else ["--balanced-worker"]
                        if balanced
                        else ["--profile"]
                        if profile
                        else ["--official"]
                        if official
                        else []
                    ),
                )
                if balanced:
                    arm_result = run_balanced_worker(
                        *runner_args,
                        arm=arm,
                        index=index,
                        profiled=balanced_profile,
                        guard_compare=guard_compare,
                        inventory=inventory,
                        env=env,
                        timeout=240 if balanced_profile else 180,
                    )
                    if guard_compare:
                        guard_results.append(arm_result)
                    elif not balanced_profile:
                        balanced_results.append(arm_result)
                    emit("R15_POOL_ARM_EXIT", {"arm": arm, "index": index, "exit_code": 0})
                else:
                    docker(*runner_args, env=env, timeout=180)
            except BaseException as exc:
                if balanced:
                    emit(
                        "R15_POOL_ARM_EXIT",
                        {
                            "arm": arm,
                            "index": index,
                            "error_class": type(exc).__name__,
                            "exit_code": exc.returncode
                            if isinstance(exc, subprocess.CalledProcessError)
                            else None,
                        },
                    )
                raise
            finally:
                # Exact disposable names only. Runner --rm may already have removed it.
                subprocess.run(["docker", "rm", "-f", runner], capture_output=True, timeout=30)
                docker("rm", "-fv", pg_name)
        if guard_compare:
            from r15_linux_guard_profile import compare_guard_arms

            emit("R15_POOL_GUARD_COMPARISON", compare_guard_arms(guard_results))
        elif balanced and not balanced_profile:
            comparison = compare_balanced_arms(balanced_results)
            emit("R15_POOL_BALANCED_COMPARISON", comparison)
            if comparison["status"] == "NOT_MET":
                raise RuntimeError("balanced comparison performance or evidence not met")
    finally:
        docker("network", "rm", network)


def summarize(values):
    values = sorted(values)
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "p50_ms": round(values[math.ceil(len(values) * 0.5) - 1], 3),
        "p95_ms": round(values[math.ceil(len(values) * 0.95) - 1], 3),
        "max_ms": round(values[-1], 3),
    }


class PrototypePool:
    """Test-only bounded exclusive leases; no background worker or retry.

    Each pool has exactly one fixture DSN. Reset via DISCARD ALL outside a
    transaction, disable automatic prepared statements in both arms. Failed
    physical connections are discarded; never retry an in-flight transaction.
    """

    def __init__(self, connect, dsn, role, record):
        self.connect = connect
        self.dsn = dsn
        self.role = role
        self.record = record
        self.slots = BoundedSemaphore(POOL_LIMIT)
        self.idle = queue.LifoQueue()
        self.counts = Counter()
        self.lock = Lock()

    def count(self, key):
        with self.lock:
            self.counts[key] += 1

    @contextmanager
    def lease(self, timeout):
        began = time.perf_counter()
        if not self.slots.acquire(timeout=5):
            self.count("checkout_timeout")
            raise TimeoutError("prototype checkout deadline")
        conn = None
        reusable = False
        try:
            try:
                conn = self.idle.get_nowait()
            except queue.Empty:
                self.count("physical_attempt")
                physical = time.perf_counter()
                conn = self.connect(self.dsn, connect_timeout=timeout, prepare_threshold=None)
                self.record("physical." + self.role, physical)
                self.count("physical_success")
            else:
                self.count("reuse")
            self.count("leases")
            self.record("acquire." + self.role, began)
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                if not conn.closed and not conn.broken:
                    reset = time.perf_counter()
                    conn.autocommit = True
                    conn.execute("DISCARD ALL")
                    conn.autocommit = False
                    self.record("reset." + self.role, reset)
                    reusable = True
        finally:
            if conn is not None:
                if reusable:
                    self.idle.put(conn)
                else:
                    conn.close()
                    self.count("discarded")
            self.slots.release()

    def close(self):
        # All requests/threads have finished before close.
        count = 0
        while self.slots.acquire(blocking=False):
            count += 1
        try:
            assert count == POOL_LIMIT, "outstanding pooled leases"
            while not self.idle.empty():
                self.idle.get_nowait().close()
                self.count("closed")
        finally:
            for _ in range(count):
                self.slots.release()


async def worker(
    arm,
    official=False,
    profile=False,
    clock_guard=None,
    fixed_profile=False,
    guard_compare=False,
    inventory=False,
):
    # Imports only inside the isolated Linux runner; host does not need them.
    import httpx
    import psycopg
    import psycopg_pool
    import uvicorn
    from psycopg import sql

    import autoaxe
    from autoaxe.adapters import authorized_dashboard as live
    from autoaxe.domain.market import Candidate
    from autoaxe.entrypoints.api import create_app
    from autoaxe.infrastructure.authorized_market import authorized_observations
    from autoaxe.infrastructure.bff_pool import BffPool
    from autoaxe.infrastructure.db_bootstrap import provision
    from autoaxe.infrastructure.market_store import ingest, set_permission
    from autoaxe.infrastructure.sessions import create_session, revoke

    assert sys.platform.startswith("linux")
    assert arm in (
        GUARD_ORDER
        if guard_compare
        else ("direct", "max4", "max2")
        if profile
        else ("direct", "pooled")
    )
    assert not guard_compare or fixed_profile
    assert not inventory or (fixed_profile and arm == "pooled" and not guard_compare)
    assert not fixed_profile or (official and not profile and clock_guard is not None)
    arm_label = arm
    pool_max = 2 if arm == "max2" else 4
    if guard_compare:
        arm = "pooled"
    if profile:
        official = True
        arm = "direct" if arm == "direct" else "pooled"
    assert Path(autoaxe.__file__).resolve().is_relative_to(ROOT / "src")
    assert not Path("/var/run/docker.sock").exists()
    wheel = verified_wheel()
    assert psycopg_pool.__version__ == wheel["version"]
    assert str(ROOT / WHEEL) in psycopg_pool.__file__
    password = os.environ.pop("POSTGRES_PASSWORD")
    for key in tuple(os.environ):
        if key.startswith("AUTOAXE_"):
            del os.environ[key]
    os.environ["AUTOAXE_DISPOSABLE_DB"] = "true"
    os.environ["PGCONNECT_TIMEOUT"] = "5"
    issuer = "https://idp.example.test/realms/fixture"
    owner = issuer + "|linux-pool-owner"
    os.environ["AUTOAXE_OWNER_SUBJECT_REF"] = owner
    live._connections = BoundedSemaphore(8)
    address = {"host": "fixture-pg", "port": 5432}
    admin = psycopg.conninfo.make_conninfo(
        **address, dbname="postgres", user="fixture_admin", password=password
    )
    passwords = provision(admin, ROOT / "alembic.ini")

    def dsn(db, suffix):
        role = db + "_" + suffix
        return psycopg.conninfo.make_conninfo(
            **address, dbname=db, user=role, password=passwords[role]
        )

    app = dsn("autoaxe_app", "runtime")
    market = dsn("autoaxe_market", "runtime")
    reader = dsn("autoaxe_market", "read")
    os.environ["AUTOAXE_APP_RUNTIME_DSN"] = app
    os.environ["AUTOAXE_MARKET_READ_DSN"] = reader
    if official and arm == "pooled":
        os.environ["AUTOAXE_BFF_POOL_ENABLED"] = "true"
        os.environ["AUTOAXE_BFF_POOL_MIN_SIZE"] = "1"
        os.environ["AUTOAXE_BFF_POOL_MAX_SIZE"] = str(pool_max)
        os.environ["AUTOAXE_BFF_POOL_MAX_WAITING"] = "8"
        os.environ["AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT"] = "2"

    def clock(conn):
        if clock_guard is not None:
            clock_guard.check()
        return min(datetime.now(UTC), conn.execute("SELECT clock_timestamp()").fetchone()[0])

    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
        for source in ("yfinance", "treasury"):
            set_permission(
                conn,
                source,
                approved=True,
                fetch=True,
                storage=True,
                redistribution=False,
                trading=False,
                evidence="Linux pool fixture",
            )
        now = clock(conn)
        months = [now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)]
        for _ in range(5):
            months.append((months[-1] - timedelta(days=1)).replace(day=1))
        months.reverse()
        for month in months:
            name = "observations_" + month.strftime("%Y%m")
            end = (month + timedelta(days=32)).replace(day=1)
            if conn.execute("SELECT to_regclass(%s)", ("market." + name,)).fetchone()[0] is None:
                conn.execute(
                    sql.SQL(
                        "CREATE TABLE {} PARTITION OF market.observations "
                        "FOR VALUES FROM ({}) TO ({})"
                    ).format(sql.Identifier("market", name), sql.Literal(month), sql.Literal(end))
                )
    with psycopg.connect(admin, dbname="autoaxe_app") as conn:
        conn.execute(
            "INSERT INTO identity.user_grants(subject_ref,role,scopes) "
            "VALUES (%s,'viewer','[\"indicators:read\"]'::jsonb)",
            (owner,),
        )
    with psycopg.connect(app) as conn:
        expiry = clock(conn) + timedelta(hours=1)
        sessions = [create_session(conn, owner, issuer, expiry)[0] for _ in range(9)]
    with psycopg.connect(reader) as conn:
        cutoff = clock(conn)
    seeded = time.monotonic()
    for i, month in enumerate(months):
        end = min((month + timedelta(days=32)).replace(day=1), now)
        for sid in SERIES:
            with psycopg.connect(market) as conn:
                receipt = clock(conn)
                for n in range(70):
                    if clock_guard is not None:
                        clock_guard.check()
                    event = month + (end - month) * (n + 1) / 71
                    assert ingest(
                        conn,
                        Candidate(
                            sid, f"seed-{i}-{n}", f"{10 + n % 20}.125", event, receipt, receipt
                        ),
                    )[1:] == (1, True)
    with psycopg.connect(reader) as conn:
        for sid in SERIES:
            assert (
                authorized_observations(conn, series_id=sid, cutoff=cutoff, private_use=True) == []
            )
    with psycopg.connect(admin, dbname="autoaxe_market") as conn:
        conn.execute("ANALYZE market.observations")
        counts = conn.execute(
            "SELECT tableoid::regclass::text,count(*) FROM market.observations "
            "GROUP BY tableoid ORDER BY 1"
        ).fetchall()
        assert len(counts) == 6 and all(n == 210 for _, n in counts)
    emit("R15_POOL_SEED", {"arm": arm, "seconds": time.monotonic() - seeded, "counts": counts})

    original = psycopg.connect
    labels = {app: "identity", reader: "market_read", market: "writer"}
    metrics = defaultdict(list)
    connections = Counter()
    lock = Lock()
    measuring = True
    profiler = None
    if profile or fixed_profile:
        from r15_linux_pool_profile import StageProfile

        profiler = StageProfile(summarize, enhanced=fixed_profile, guard_waits=guard_compare)
    resources = None
    if fixed_profile:
        from r15_linux_pool_profile import ResourceProfile

        resources = ResourceProfile(summarize)
        assert psycopg.__version__ == "3.3.9"
        if guard_compare:
            assert psycopg.pq.__impl__ == "binary"

    def record(label, began):
        with lock:
            if measuring:
                metrics[label].append((time.perf_counter() - began) * 1000)

    pools = (
        {key: PrototypePool(original, key, labels[key], record) for key in (app, reader)}
        if arm == "pooled" and not official
        else {}
    )

    def connect(conninfo="", *args, **kwargs):
        label = labels.get(conninfo)
        if label is None:
            return original(conninfo, *args, **kwargs)
        if conninfo in pools:
            assert not args and set(kwargs) <= {"connect_timeout"}
            return pools[conninfo].lease(kwargs.get("connect_timeout", 5))
        began = time.perf_counter()
        with lock:
            if measuring:
                connections[label] += 1
        # Official direct arm preserves the application's native signature and
        # default prepared-statement policy; legacy prototype preserves its
        # historical prepare_threshold=None comparison in both arms.
        failure = None
        try:
            if official:
                conn = original(conninfo, *args, **kwargs)
            else:
                conn = original(conninfo, *args, prepare_threshold=None, **kwargs)
        except BaseException as exc:
            failure = type(exc).__name__
            raise
        finally:
            if profiler is not None:
                profiler.elapsed("connect", label, began, failure)
        record("physical." + label, began)
        record("acquire." + label, began)
        return conn

    psycopg.connect = connect
    api = create_app()
    assert api.state.bff_pool is None
    assert api.state.bff_pool_enabled == (official and arm == "pooled")
    if profiler is not None:
        if guard_compare:
            from r15_linux_guard_profile import install_guard_variant

            install_guard_variant(profiler, arm_label)
        profiler.install()
    from r15_shutdown_probe import DiagnosticServer

    server = (DiagnosticServer if official else uvicorn.Server)(
        uvicorn.Config(
            profiler.wrap_app(api) if profiler is not None else api,
            host="127.0.0.1",
            port=0,
            log_level="error",
            lifespan="on" if official else "off",
            timeout_graceful_shutdown=3,
        )
    )
    inventory_probe = None
    if inventory:
        from r15_pool_inventory import InventoryProfile

        inventory_probe = InventoryProfile(summarize)
    server_task = asyncio.create_task(server.serve())
    stop = Event()
    samples = []
    committed = {sid: [] for sid in SERIES}
    aborted = []
    finished = asyncio.Event()
    monitor = None
    workload = None
    result = {}
    if guard_compare:
        result["guard_variant"] = arm_label
        result["pool_max_per_role"] = pool_max
    official_pool = None

    def library_stats():
        if official_pool is None:
            return {}
        # Read the real psycopg_pool counters without replacing any library
        # methods. The _pools access is deliberately test-only. Counters are
        # cumulative from startup; no per-lease percentile is inferred from
        # integer aggregate wait_ms. Usage_ms is not tracked by getconn/putconn.
        return {role: pool.get_stats() for role, pool in official_pool._pools.items()}

    def borrow(role, dsn):
        if official_pool is not None:
            return official_pool.lease(role, dsn)
        return psycopg.connect(dsn)

    def sample():
        with original(admin, autocommit=True) as conn:
            while not stop.is_set():
                samples.append(
                    conn.execute(
                        "SELECT usename,state,wait_event_type,count(*) FROM pg_stat_activity "
                        "WHERE usename=ANY(%s) GROUP BY usename,state,wait_event_type",
                        (list(ROLES),),
                    ).fetchall()
                )
                if resources is not None:
                    resources.sample_if_due(samples[-1])
                if inventory_probe is not None:
                    inventory_probe.sample(library_stats, samples[-1])
                stop.wait(0.1)

    def write(sid, index):
        began = time.perf_counter()
        rolled = None
        with psycopg.connect(market) as conn:

            def limits():
                conn.execute("SET LOCAL lock_timeout='8s'")
                conn.execute("SET LOCAL statement_timeout='10s'")

            def item(key, value):
                stamp = clock(conn)
                return Candidate(sid, key, value, stamp, stamp, stamp)

            if index % 5 == 0:
                limits()
                rolled, rev, inserted = ingest(conn, item(f"rollback-{index}", "99.125"))
                assert (rev, inserted) == (1, True)
                conn.rollback()
            limits()
            candidate = item(f"live-{index}", f"{30 + index % 20}.125")
            oid, rev, inserted = ingest(conn, candidate)
            assert (rev, inserted) == (1, True)
            assert ingest(conn, candidate) == (oid, 1, False)
        record("writer_rollback" if rolled else "writer", began)
        return oid, rolled

    async def writer_loop(sid, deadline):
        index = 0
        anchor = time.monotonic()
        while index < 24 if fixed_profile else time.monotonic() < deadline:
            began = time.monotonic()
            if fixed_profile:
                profiler.observe(
                    "cadence.writer.start_late", max(0, began - anchor - index * 2.5) * 1000
                )
            if profiler is not None:
                oid, rolled = await asyncio.to_thread(profiler.run, "writer", write, sid, index)
            else:
                oid, rolled = await asyncio.to_thread(write, sid, index)
            committed[sid].append((index, oid))
            if rolled:
                aborted.append(rolled)
            index += 1
            if fixed_profile:
                record("cadence.writer", began)
            until = began + 2.5 if fixed_profile else min(deadline, began + 2.5)
            await asyncio.sleep(max(0, until - time.monotonic()))

    async def writers(deadline):
        async with asyncio.TaskGroup() as group:
            for sid in SERIES:
                group.create_task(writer_loop(sid, deadline))
        finished.set()

    async def request(client, endpoint, label):
        began = time.perf_counter()
        inventory_began = time.monotonic() if inventory_probe is not None else None
        response = await client.get(PATH + endpoint)
        record(label, began)
        if inventory_probe is not None:
            inventory_probe.request(label, inventory_began, time.monotonic())
        assert response.status_code == 200, (endpoint, response.status_code)
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    async def rest(client, sid, deadline):
        previous = dict.fromkeys(SERIES, SEED)
        index = 0
        anchor = time.monotonic()
        while index < 30 if fixed_profile else time.monotonic() < deadline:
            began = time.monotonic()
            if fixed_profile:
                profiler.observe(
                    "cadence.rest.start_late", max(0, began - anchor - index * 2) * 1000
                )
            body = await request(client, "snapshot", "http.snapshot")
            versions = body["meta"]["versions"]
            assert all(versions[k] >= previous[k] for k in SERIES)
            previous = {k: versions[k] for k in SERIES}
            rows = (await request(client, f"market/{sid}?limit=200", "http.history"))["data"]
            assert len(rows) == len({r["event_key"] for r in rows}) == 200
            assert all(not r["event_key"].startswith("rollback-") for r in rows)
            index += 1
            if fixed_profile:
                record("cadence.rest", began)
            until = began + 2 if fixed_profile else min(deadline, began + 2)
            await asyncio.sleep(max(0, until - time.monotonic()))

    async def event(lines):
        async with asyncio.timeout(15):
            async for line in lines:
                if not line:
                    continue
                assert line.startswith("event: ")
                payload = await anext(lines)
                assert payload.startswith("data: ")
                return line[7:], json.loads(payload[6:])
        raise AssertionError("unexpected EOF")

    async def consume(lines):
        versions = {sid: [] for sid in SERIES}
        heartbeats = 0
        while True:
            name, body = await event(lines)
            if name == "market.invalidate":
                sid = body["aggregate_id"]
                version = SEED + len(versions[sid]) + 1
                assert body == {
                    **METADATA,
                    "aggregate_id": sid,
                    "aggregate_version": version,
                    "event_type": "market.observation.recorded",
                }
                versions[sid].append(version)
            elif name == "market.refresh":
                assert body == METADATA
            else:
                assert (name, body) == ("heartbeat", METADATA)
                heartbeats += 1
                if finished.is_set():
                    expected = {
                        s: list(range(SEED + 1, SEED + len(committed[s]) + 1)) for s in SERIES
                    }
                    if versions == expected:
                        return heartbeats, versions

    async def prototype_connect_probe(origin):
        with original(reader) as retained:
            assert retained.execute("SELECT 1").fetchone() == (1,)
            retained.commit()
            with original(admin, autocommit=True) as conn:
                conn.execute("REVOKE CONNECT ON DATABASE autoaxe_market FROM autoaxe_market_read")
            try:
                try:
                    fresh = original(reader, connect_timeout=3)
                except psycopg.OperationalError:
                    fresh_denied = True
                else:
                    fresh.close()
                    fresh_denied = False
                assert fresh_denied
                assert retained.execute("SELECT 1").fetchone() == (1,)
                async with httpx.AsyncClient(
                    base_url=origin,
                    trust_env=False,
                    timeout=10,
                    cookies={"__Host-autoaxe-sid": sessions[0]},
                ) as client:
                    response = await client.get(PATH + "snapshot")
                    result["connect_revoke_only"] = {
                        "fresh_connect_denied": fresh_denied,
                        "retained_sql_works": True,
                        "snapshot_http_status": response.status_code,
                    }
                    assert response.status_code == (200 if arm == "pooled" else 503)
            finally:
                with original(admin, autocommit=True) as conn:
                    conn.execute("GRANT CONNECT ON DATABASE autoaxe_market TO autoaxe_market_read")

    async def official_connect_probe(origin, heads):
        result["connect_revoke_only"] = {}
        for role, dsn_value, database, principal in (
            ("identity", app, "autoaxe_app", "autoaxe_app_runtime"),
            ("market_read", reader, "autoaxe_market", "autoaxe_market_read"),
        ):
            grant_sql = sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(database), sql.Identifier(principal)
            )
            revoke_sql = sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
                sql.Identifier(database), sql.Identifier(principal)
            )
            async with httpx.AsyncClient(
                base_url=origin,
                trust_env=False,
                timeout=15,
                cookies={"__Host-autoaxe-sid": sessions[0]},
            ) as client:
                async with client.stream("GET", PATH + "stream") as active:
                    assert active.status_code == 200
                    lines = active.aiter_lines()
                    assert await event(lines) == ("ready", METADATA)
                    with original(dsn_value) as retained:
                        assert retained.execute("SELECT 1").fetchone() == (1,)
                        retained.commit()
                        with original(admin, autocommit=True) as conn:
                            conn.execute(revoke_sql)
                        try:
                            try:
                                fresh = original(dsn_value, connect_timeout=3)
                            except psycopg.OperationalError:
                                pass
                            else:
                                fresh.close()
                                raise AssertionError("fresh connection survived CONNECT revoke")
                            assert retained.execute("SELECT 1").fetchone() == (1,)
                            statuses = {}
                            for endpoint in ("snapshot", "market/VIX"):
                                response = await client.get(PATH + endpoint)
                                statuses[endpoint] = response.status_code
                                assert response.status_code == 503, (role, endpoint, statuses)
                                assert response.headers["cache-control"] == "no-store"
                                assert response.json()["error"]["code"] == "HTTP_503"
                            async with asyncio.timeout(10):
                                name, body = await event(lines)
                                while name == "heartbeat":
                                    name, body = await event(lines)
                                assert (name, body) == (
                                    "resync",
                                    {"reason": "authority_unavailable"},
                                )
                                async for line in lines:
                                    assert not line, "data after terminal resync"
                            result["connect_revoke_only"][role] = {
                                "fresh_connect_denied": True,
                                "retained_sql_works": True,
                                "rest_statuses": statuses,
                                "sse_terminal_resync_eof": True,
                            }
                        finally:
                            with original(admin, autocommit=True) as conn:
                                conn.execute(grant_sql)
                # Restored grant is a separate recovery phase. Wait for the
                # minimum inventory before a single recovery request.
                if official_pool is not None:
                    await asyncio.to_thread(official_pool._pools[role].wait, 12)
                recovered = await client.get(PATH + "snapshot")
                assert recovered.status_code == 200, (role, recovered.status_code)
                assert recovered.json()["meta"]["versions"]["VIX"] == heads["VIX"]
                result["connect_revoke_only"][role]["recovered_snapshot"] = 200

    try:
        async with asyncio.timeout(20 if official else 10):
            while not server.started:
                if server_task.done():
                    server_task.result()
                    raise AssertionError("Uvicorn failed to start")
                await asyncio.sleep(0.01)
        if official and arm == "pooled":
            official_pool = api.state.bff_pool
            assert isinstance(official_pool, BffPool)
            assert all(not pool.closed for pool in official_pool._pools.values())
            result["official_startup_stats"] = library_stats()
            assert all(s["pool_max"] == pool_max for s in library_stats().values())
            if inventory_probe is not None:
                inventory_probe.mark("admission")
                inventory_probe.sample(library_stats, None, force=True)
        else:
            assert api.state.bff_pool is None
        port = server.servers[0].sockets[0].getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        async with AsyncExitStack() as stack:
            clients = [
                await stack.enter_async_context(
                    httpx.AsyncClient(
                        base_url=origin,
                        trust_env=False,
                        timeout=15,
                        cookies={"__Host-autoaxe-sid": sid},
                    )
                )
                for sid in sessions
            ]
            streams = []
            monitor = asyncio.create_task(asyncio.to_thread(sample))
            for client in clients[:8]:
                response = await stack.enter_async_context(client.stream("GET", PATH + "stream"))
                assert response.status_code == 200
                lines = response.aiter_lines()
                assert await event(lines) == ("ready", METADATA)
                streams.append(lines)
            assert (await clients[8].get(PATH + "stream")).status_code == 503
            if clock_guard is not None:
                await clock_guard.begin_workload()
            began = time.monotonic()
            if inventory_probe is not None:
                inventory_probe.mark("workload")
                inventory_probe.sample(library_stats, None, force=True)
            deadline = began + DURATION
            async with asyncio.timeout(90):
                async with asyncio.TaskGroup() as group:
                    consumers = [group.create_task(consume(lines)) for lines in streams]
                    reads = [
                        group.create_task(rest(c, SERIES[i % 3], deadline))
                        for i, c in enumerate(clients[:8])
                    ]
                    writes = group.create_task(writers(deadline))
                    await writes
                    await asyncio.gather(*reads)
                    workload = time.monotonic() - began
                    if inventory_probe is not None:
                        inventory_probe.mark("drain")
                        inventory_probe.sample(library_stats, None, force=True)
                    if clock_guard is not None:
                        await clock_guard.end_workload()
            drain = time.monotonic() - began - workload
            heads = {sid: SEED + len(rows) for sid, rows in committed.items()}
            assert all(len(rows) >= 3 for rows in committed.values())
            assert all(t.result()[0] >= 3 for t in consumers)
            total = sum(map(len, committed.values()))
            assert all(sum(map(len, t.result()[1].values())) == total for t in consumers)
            measuring = False
            if profiler is not None:
                profiler.enabled = False
                result["stage_profile"] = profiler.report()
                # Require the timing hooks to have reached real request handlers,
                # not silently measured an unrelated API path.
                for lane in ("snapshot", "history", "sse_poll", "writer"):
                    assert profiler.counts[f"handler.{lane}.wall"] > 0, lane
                for lane in ("snapshot", "history"):
                    assert (
                        profiler.counts[f"schedule.{lane}.asgi_to_handler"]
                        == profiler.counts[f"handler.{lane}.wall"]
                    ), lane
            stop.set()
            await asyncio.wait_for(monitor, timeout=10)
            monitor = None
            if inventory_probe is not None:
                inventory_probe.mark("end")
                result["inventory_profile"] = inventory_probe.report()
            result["pool_workload_counts"] = {p.role: dict(p.counts) for p in pools.values()}
            if official:
                result["official_workload_stats_including_startup"] = library_stats()
            result["drain_seconds"] = drain
            result["heads"] = heads
            result["invalidations"] = total * 8
            result["heartbeats"] = [t.result()[0] for t in consumers]
        # Independent post-load DB audits.
        with original(admin, dbname="autoaxe_market") as conn:
            for table in ("observations", "source_events"):
                assert (
                    dict(
                        conn.execute(
                            sql.SQL(
                                "SELECT series_id,count(*) FROM market.{} GROUP BY series_id"
                            ).format(sql.Identifier(table))
                        ).fetchall()
                    )
                    == heads
                )
            assert (
                dict(
                    conn.execute("SELECT series_id,version FROM market.series_versions").fetchall()
                )
                == heads
            )
            assert (
                dict(
                    conn.execute(
                        "SELECT series_id,aggregate_version FROM market.latest_observations"
                    ).fetchall()
                )
                == heads
            )
            for sid, rows in committed.items():
                stored = conn.execute(
                    "SELECT o.source_event_key,o.observation_id::text,o.series_version,"
                    "o.revision,e.revision,o.value::text,w.envelope->'payload' "
                    "FROM market.observations o JOIN market.source_events e "
                    "USING(observation_id,partition_at) JOIN ops.outbox w "
                    "ON w.aggregate_type='market_series' AND w.aggregate_id=o.series_id "
                    "AND w.aggregate_version=o.series_version "
                    "WHERE o.series_id=%s AND o.series_version>%s ORDER BY o.series_version",
                    (sid, SEED),
                ).fetchall()
                assert len(stored) == len(rows)
                for i, ((index, oid), row) in enumerate(zip(rows, stored, strict=True), 1):
                    assert row == (
                        f"live-{index}",
                        oid,
                        SEED + i,
                        1,
                        1,
                        f"{30 + index % 20}.125",
                        {"observation_id": oid, "revision": 1, "quality": "valid"},
                    )
                assert conn.execute(
                    "SELECT count(*) FROM ops.outbox "
                    "WHERE aggregate_type='market_series' AND aggregate_id=%s "
                    "AND event_type='market.observation.recorded' AND schema_version=1",
                    (sid,),
                ).fetchone() == (heads[sid],)
            assert conn.execute(
                "SELECT count(*) FROM market.source_events WHERE source_event_key LIKE 'rollback-%'"
            ).fetchone() == (0,)
            assert conn.execute(
                "SELECT count(*) FROM ops.outbox "
                "WHERE envelope->'payload'->>'observation_id'=ANY(%s)",
                (aborted,),
            ).fetchone() == (0,)
        # Same role/transaction/authority checks in both arms, outside timings.
        with borrow("identity", app) as conn:
            assert conn.execute("SELECT current_user,current_database()").fetchone() == (
                "autoaxe_app_runtime",
                "autoaxe_app",
            )
            initial = conn.execute("SHOW application_name").fetchone()[0]
            conn.execute("SET application_name='pool-isolation-sentinel'")
            pid = conn.info.backend_pid
        with borrow("identity", app) as conn:
            assert conn.execute("SHOW application_name").fetchone()[0] == initial
            if arm == "pooled" and not official:
                assert conn.info.backend_pid == pid
        with borrow("market_read", reader) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            assert conn.execute("SELECT current_user,current_database()").fetchone() == (
                "autoaxe_market_read",
                "autoaxe_market",
            )
            assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)
        with borrow("market_read", reader) as conn:
            assert conn.execute("SHOW transaction_read_only").fetchone() == ("off",)
        with original(app) as conn:
            revoke(conn, sessions[-1])
        async with httpx.AsyncClient(
            base_url=origin, trust_env=False, cookies={"__Host-autoaxe-sid": sessions[-1]}
        ) as client:
            for endpoint in ("snapshot", "market/VIX", "stream"):
                assert (await client.get(PATH + endpoint)).status_code == 401
        result["role_transaction_revocation_checks"] = True
        # CONNECT revoke alone is not a disconnect. Deliberately measure this
        # semantic difference outside the timed workload. A pooled HTTP 200
        # here is a security/availability contract gap, NOT a success criterion
        # for production pooling. Restore the fixture-only grant even on error.
        if official:
            await official_connect_probe(origin, heads)
        else:
            await prototype_connect_probe(origin)
        with original(admin, autocommit=True) as conn:
            result["runtime_sessions_before_pool_close"] = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)", (list(ROLES),)
            ).fetchone()[0]
        if official:
            result["official_post_probe_stats"] = library_stats()
            # Actual app lifespan closes the resources; do not pre-close.
            server.should_exit = True
            await asyncio.wait_for(server_task, timeout=20)
            result["strict_shutdown"] = server.shutdown_evidence(server_task, strict=True)
            assert api.state.bff_pool is None
            if official_pool is not None:
                assert all(pool.closed for pool in official_pool._pools.values())
            result["official_lifespan_closed"] = True
        for pool in pools.values():
            pool.close()
        async with asyncio.timeout(10):
            while True:
                permits = 0
                while live._connections.acquire(blocking=False):
                    permits += 1
                for _ in range(permits):
                    live._connections.release()
                with original(admin, autocommit=True) as conn:
                    remaining = conn.execute(
                        "SELECT count(*) FROM pg_stat_activity WHERE usename=ANY(%s)",
                        (list(ROLES),),
                    ).fetchone()[0]
                if permits == 8 and remaining == 0:
                    break
                await asyncio.sleep(0.1)
        result["returned_permits"] = permits
        result["runtime_sessions_after_close"] = remaining
        result["passed"] = True
    finally:
        if profiler is not None:
            profiler.enabled = False
        stop.set()
        try:
            if monitor is not None:
                await asyncio.wait_for(monitor, timeout=10)
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(server_task, timeout=20 if official else 10)
            finally:
                psycopg.connect = original
                if profiler is not None:
                    profiler.close()
                    result.setdefault("stage_profile", profiler.report())
                if resources is not None:
                    result["resources"] = resources.report()
                if inventory_probe is not None:
                    result.setdefault("inventory_profile", inventory_probe.report())
                for pool in pools.values():
                    pool.close()
                if official and "official_workload_stats_including_startup" not in result:
                    result["official_partial_stats"] = library_stats()
                peaks = Counter()
                for rows in samples:
                    totals = Counter()
                    for role, state, wait, count in rows:
                        totals[role] += count
                        totals["total"] += count
                        if wait == "Lock":
                            totals["lock_wait"] += count
                        if state == "idle in transaction":
                            totals["idle_in_tx"] += count
                    peaks |= totals
                emit(
                    "R15_POOL_RESULT",
                    {
                        "mode": "inventory-profile"
                        if inventory
                        else "guard-profile"
                        if guard_compare
                        else "balanced-profile"
                        if fixed_profile
                        else "profile"
                        if profile
                        else "official"
                        if official
                        else "prototype",
                        "arm": arm_label,
                        "workload_seconds": workload,
                        "target_seconds": DURATION,
                        "commits": {s: len(rows) for s, rows in committed.items()},
                        "rollbacks": len(aborted),
                        "direct_physical_attempts": dict(connections),
                        "pool_counts_final": {p.role: dict(p.counts) for p in pools.values()},
                        "timings": {k: summarize(v) for k, v in metrics.items()},
                        "sample_count": len(samples),
                        "sampled_peaks": dict(peaks),
                        "rest_per_second": None
                        if workload is None
                        else (len(metrics["http.snapshot"]) + len(metrics["http.history"]))
                        / workload,
                        **result,
                    },
                )


if __name__ == "__main__":
    if sys.flags.optimize:
        raise SystemExit("benchmark requires enabled assertions")
    if os.getenv("AUTOAXE_R15_LINUX_POOL") != "1":
        raise SystemExit("explicit AUTOAXE_R15_LINUX_POOL=1 required")
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--worker":
        assert len(sys.argv) == 3 or sys.argv[3] in (
            "--official",
            "--profile",
            "--balanced-worker",
            "--balanced-profile-worker",
            "--guard-profile-worker",
            "--inventory-profile-worker",
        )
        if sys.argv[-1] in (
            "--balanced-worker",
            "--balanced-profile-worker",
            "--guard-profile-worker",
            "--inventory-profile-worker",
        ):
            from r15_clock_monitor import run_monitored

            arm = sys.argv[2]
            index = int(os.environ["AUTOAXE_R15_BALANCED_INDEX"])
            guard_compare = "--guard-profile-worker" in sys.argv
            inventory = "--inventory-profile-worker" in sys.argv
            order = (
                ("pooled",)
                if inventory
                else GUARD_ORDER
                if guard_compare
                else ("direct", "pooled", "pooled", "direct")
            )
            assert 1 <= index <= len(order) and order[index - 1] == arm
            asyncio.run(
                run_monitored(
                    lambda guard: worker(
                        arm,
                        official=True,
                        clock_guard=guard,
                        fixed_profile="--balanced-profile-worker" in sys.argv
                        or guard_compare
                        or inventory,
                        guard_compare=guard_compare,
                        inventory=inventory,
                    ),
                    lambda report: emit("R15_POOL_CLOCK", {"arm": arm, "index": index, **report}),
                    emit_fault=lambda fault: emit(
                        "R15_POOL_CLOCK_FAULT", {"arm": arm, "index": index, **fault}
                    ),
                )
            )
        else:
            asyncio.run(
                worker(sys.argv[2], official=len(sys.argv) == 4, profile="--profile" in sys.argv)
            )
    elif sys.argv[1:] == ["--profile"]:
        host(official=True, profile=True)
    elif sys.argv[1:] == ["--official"]:
        host(official=True)
    elif sys.argv[1:] == ["--balanced"]:
        host(official=True, balanced=True)
    elif sys.argv[1:] == ["--balanced-profile"]:
        host(official=True, balanced=True, balanced_profile=True)
    elif sys.argv[1:] == ["--guard-profile"]:
        host(official=True, balanced=True, balanced_profile=True, guard_compare=True)
    elif sys.argv[1:] == ["--inventory-profile"]:
        host(official=True, balanced=True, balanced_profile=True, inventory=True)
    elif len(sys.argv) == 1:
        host()
    else:
        raise SystemExit("unexpected arguments")
