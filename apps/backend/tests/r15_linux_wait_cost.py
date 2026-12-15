"""Opt-in driver-wait microdiagnostic, isolated from the mixed workload.

Both real DB variants keep a six-second wait cap. The base-only variant
is bound to one disposable connection instance, never a production pool.
No-timeout comparison is limited to a preloaded local synthetic socket.
"""

import math
import os
import secrets
import socket
import subprocess
import sys
import time
from functools import partial
from pathlib import Path

from r15_linux_pool_benchmark import IMAGE, PG, ROOT, WHEEL, docker, emit, verified_wheel

OPT_IN = "AUTOAXE_R15_WAIT_COST"
ORDER = ("A", "B", "B", "A", "B", "A", "A", "B")


def host(*, guard_batch=False):
    for image in (IMAGE, PG):
        docker("image", "inspect", image, "--format", "{{.Id}} {{.Os}} {{.Architecture}}")
    emit("R15_WAIT_WHEEL", verified_wheel())
    tag = ("r15-pool-guard-batch-" if guard_batch else "r15-pool-wait-cost-") + secrets.token_hex(5)
    net, pg, runner = (tag + suffix for suffix in ("-net", "-pg", "-runner"))
    env = {**os.environ, "POSTGRES_PASSWORD": secrets.token_urlsafe(32)}
    docker("network", "create", "--internal", net)
    pg_id = None
    try:
        assert (
            docker(
                "network",
                "inspect",
                net,
                "--format",
                "{{.Internal}}",
                capture_output=True,
                text=True,
            ).stdout.strip()
            == "true"
        )
        pg_id = docker(
            "run",
            "-d",
            "--pull",
            "never",
            "--name",
            pg,
            "--network",
            net,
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
            capture_output=True,
            text=True,
        ).stdout.strip()
        deadline = time.monotonic() + 45
        while subprocess.run(
            ["docker", "exec", pg_id, "pg_isready", "-h", "127.0.0.1", "-U", "fixture_admin"],
            capture_output=True,
            timeout=5,
        ).returncode:
            assert time.monotonic() < deadline
            time.sleep(0.3)
        assert docker("port", pg_id, capture_output=True, text=True).stdout.strip() == ""
        docker(
            "run",
            "--rm",
            "--pull",
            "never",
            "--name",
            runner,
            "--network",
            net,
            "--mount",
            f"type=bind,source={ROOT},target=/fixture/backend,readonly",
            "-e",
            f"PYTHONPATH=/fixture/backend/src:/fixture/backend/{WHEEL.as_posix()}",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            ("AUTOAXE_R15_GUARD_BATCH" if guard_batch else OPT_IN) + "=1",
            "--entrypoint",
            "/app/.venv/bin/python",
            IMAGE,
            "/fixture/backend/tests/"
            + ("r15_linux_guard_batch.py" if guard_batch else "r15_linux_wait_cost.py"),
            "--worker",
            env=env,
            timeout=180 if guard_batch else 90,
        )
    finally:
        subprocess.run(["docker", "rm", "-f", runner], capture_output=True, timeout=30)
        if pg_id is not None:
            docker("rm", "-fv", pg_id)
        docker("network", "rm", net)


def quantiles(ns):
    values = sorted(ns)
    return {
        "n": len(values),
        "p50_us": values[math.ceil(len(values) / 2) - 1] / 1000,
        "p95_us": values[math.ceil(len(values) * 0.95) - 1] / 1000,
        "mean_us": sum(values) / len(values) / 1000,
    }


def compare(name, prepare, operate, count):
    all_samples = {label: {"wall": [], "cpu": []} for label in ("A", "B")}
    for index, label in enumerate(ORDER, 1):
        prepare(label)
        wall, cpu = [], []
        for _ in range(count):
            began = time.perf_counter_ns()
            cpu_began = time.thread_time_ns()
            operate(label)
            cpu.append(time.thread_time_ns() - cpu_began)
            wall.append(time.perf_counter_ns() - began)
        all_samples[label]["wall"].extend(wall)
        all_samples[label]["cpu"].extend(cpu)
        emit(
            "R15_WAIT_BLOCK",
            {
                "test": name,
                "index": index,
                "variant": label,
                "wall": quantiles(wall),
                "cpu": quantiles(cpu),
            },
        )
    emit(
        "R15_WAIT_AGGREGATE",
        {
            "test": name,
            "variants": {
                label: {kind: quantiles(samples) for kind, samples in values.items()}
                for label, values in all_samples.items()
            },
        },
    )


def worker():
    import psycopg
    import psycopg_pool
    from psycopg.generators import WAIT_R
    from psycopg.waiting import wait

    import autoaxe
    from autoaxe.infrastructure.bff_pool import IO_WAIT_SECONDS, _PoolConnection

    assert sys.platform.startswith("linux") and not Path("/var/run/docker.sock").exists()
    assert Path(autoaxe.__file__).resolve().is_relative_to(ROOT / "src")
    assert psycopg.__version__ == "3.3.9" and IO_WAIT_SECONDS == 6
    assert psycopg_pool.__version__ == verified_wheel()["version"]
    assert str(ROOT / WHEEL) in psycopg_pool.__file__
    assert psycopg.pq.__impl__ == "binary"
    password = os.environ.pop("POSTGRES_PASSWORD")
    with _PoolConnection.connect(
        host="fixture-pg",
        port=5432,
        dbname="postgres",
        user="fixture_admin",
        password=password,
        autocommit=True,
        connect_timeout=3,
        prepare_threshold=None,
    ) as conn:
        conn.execute("SET statement_timeout='1s'")
        pid = conn.info.backend_pid
        protected = conn.wait
        base = partial(psycopg.Connection.wait, conn, timeout=IO_WAIT_SECONDS)
        for _ in range(100):
            assert conn.execute("SELECT 1", prepare=False).fetchone() == (1,)

        def prepare(label):
            conn.wait = protected if label == "B" else base

        def operate(_):
            assert conn.execute("SELECT 1", prepare=False).fetchone() == (1,)

        try:
            compare("real_select1_protected_both", prepare, operate, 200)
            assert conn.info.backend_pid == pid and not conn.closed
        except BaseException:
            conn.close()
            raise
        finally:
            conn.wait = protected
    left, right = socket.socketpair()
    try:
        # Always preloaded with a byte before invoking wait. No live DB uses
        # an unbounded wait; host hard deadline contains a broken synthetic test.
        def operation():
            yield WAIT_R
            assert left.recv(1) == b"x"
            return 1

        def operate_socket(label):
            right.sendall(b"x")
            assert (
                wait(
                    operation(),
                    left.fileno(),
                    interval=0.1,
                    timeout=None if label == "A" else IO_WAIT_SECONDS,
                )
                == 1
            )

        compare("synthetic_ready_socket", lambda _: None, operate_socket, 2000)
    finally:
        left.close()
        right.close()
    emit(
        "R15_WAIT_RESULT",
        {
            "passed": True,
            "real_ops": 1600,
            "synthetic_ops": 16000,
            "driver": psycopg.__version__,
            "implementation": psycopg.pq.__impl__,
            "wait_impl": wait.__name__,
            "real_wait_cap_both": IO_WAIT_SECONDS,
        },
    )


if __name__ == "__main__":
    if os.environ.get(OPT_IN) != "1":
        raise SystemExit("explicit disposable fixture opt-in required")
    if sys.argv[1:] == ["--worker"]:
        worker()
    elif not sys.argv[1:]:
        host()
    else:
        raise SystemExit("unexpected arguments")
