"""Explicit fixture-only local CLI, not an authenticated API or unattended worker."""

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from typing import NoReturn

import psycopg
from psycopg.conninfo import conninfo_to_dict

from autoaxe.application.synthetic_replay_runner import (
    BACKTEST_DB,
    BACKTEST_ROLE,
    LOOPBACK_HOSTS,
    Connect,
    read_targeted_replay,
    require_fixture,
    run_targeted_replay,
)

_DSN_ENV = "AUTOAXE_FIXTURE_BACKTEST_RUNTIME_DSN"
_REQUIRED_KEYS = frozenset({"dbname", "user", "password", "host", "port"})
_ALLOWED_KEYS = _REQUIRED_KEYS | {"sslmode", "connect_timeout"}


class _Arguments(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse normally echoes unknown arguments (possibly private input).
        raise ValueError("invalid synthetic replay arguments")


def _once(values: list[str] | None, *, default: str | None = None) -> str:
    if values is None and default is not None:
        return default
    if values is None or len(values) != 1:
        raise ValueError("specify each replay argument once")
    return values[0]


def _integer(raw: object, limit: int) -> int:
    if (
        not isinstance(raw, str)
        or not raw.isascii()
        or not raw.isdecimal()
        or len(raw) > len(str(limit))
    ):
        raise ValueError("invalid bounded replay integer")
    value = int(raw)
    if not 1 <= value <= limit:
        raise ValueError("invalid bounded replay integer")
    return value


def _connect_factory() -> Connect:
    require_fixture()
    # libpq can take missing options from the process environment (notably
    # PGHOSTADDR/PGSERVICE/PGOPTIONS). Avoid ambient overrides/fallback entirely.
    if any(key.upper().startswith("PG") for key in os.environ):
        raise ValueError("ambient PostgreSQL configuration is not allowed")
    raw = os.getenv(_DSN_ENV)
    if not raw or len(raw) > 4096:
        raise ValueError("explicit fixture backtest DSN required")
    params = conninfo_to_dict(raw)
    if (
        not _REQUIRED_KEYS <= params.keys() <= _ALLOWED_KEYS
        or params["user"] != BACKTEST_ROLE
        or params["dbname"] != BACKTEST_DB
        or params["host"] not in LOOPBACK_HOSTS
        or not params["password"]
        or params.get("sslmode", "disable") not in {"disable", "prefer", "require"}
    ):
        raise ValueError("invalid fixture backtest DSN")
    port = _integer(params["port"], 65535)
    timeout = _integer(params.get("connect_timeout", "5"), 10)
    # Reconstruct an explicit loopback address. No DSN options/service/host list,
    # no DNS or second host, no password-file fallback, finite DB wait limits.
    return lambda: psycopg.connect(
        dbname=BACKTEST_DB,
        user=BACKTEST_ROLE,
        password=params["password"],
        host=params["host"],
        hostaddr=params["host"],
        port=port,
        sslmode=params.get("sslmode", "disable"),
        connect_timeout=timeout,
        gssencmode="disable",
        options="-c statement_timeout=10000 -c lock_timeout=5000",
        application_name="autoaxe_fixture_replay",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Arguments(
        allow_abbrev=False, description="Operate on one pinned synthetic replay job."
    )
    parser.add_argument("command", choices=("status", "run"))
    parser.add_argument("--owner", action="append", required=True)
    parser.add_argument("--job-id", action="append", required=True)
    parser.add_argument("--request-sha256", action="append", required=True)
    parser.add_argument("--max-steps", action="append")
    parser.add_argument("--lease-seconds", action="append")
    parser.add_argument("--cuts-per-step", action="append")
    try:
        args = parser.parse_args(argv)
        owner = _once(args.owner)
        job_id = _once(args.job_id)
        request_sha256 = _once(args.request_sha256)
        if args.command == "status":
            if any(
                values is not None
                for values in (args.max_steps, args.lease_seconds, args.cuts_per_step)
            ):
                raise ValueError("status does not accept run bounds")
            result = read_targeted_replay(
                _connect_factory(), owner=owner, job_id=job_id, request_sha256=request_sha256
            )
        else:
            result = run_targeted_replay(
                _connect_factory(),
                owner=owner,
                job_id=job_id,
                request_sha256=request_sha256,
                max_steps=_integer(_once(args.max_steps, default="1"), 16),
                lease_seconds=_integer(_once(args.lease_seconds, default="30"), 600),
                cuts_per_step=_integer(_once(args.cuts_per_step, default="1"), 16),
            )
        body = json.dumps(asdict(result), sort_keys=True, separators=(",", ":"), allow_nan=False)
    except SystemExit as exc:  # argparse --help
        return 0 if exc.code == 0 else 2
    except (Exception, KeyboardInterrupt):
        # Never echo a raw argument, database diagnostic, URL, lease, pin or
        # possibly unacknowledged progress from an earlier transaction.
        print(
            "Synthetic replay job request failed; check the fixture and exact target.",
            file=sys.stderr,
        )
        return 2
    print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
