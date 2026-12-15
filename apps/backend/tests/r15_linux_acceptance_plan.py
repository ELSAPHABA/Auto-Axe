"""Offline P2-DEFER-01..06 evidence intake and command plan; never runs acceptance.

Run from the intended local checkout, initially without --evidence-dir to obtain
the binding. On a separately approved Linux target, preserve independently
reviewed evidence outside Git. manifest.json must contain {binding, files},
where files maps the fixed filenames below to their SHA256 digests. Hashes bind
bytes, not the truth, freshness or authorization of observations. Even a complete
bundle requires independent human review. Exit 2 blocked, 3 review required.

For post-run review, also record run_id in the preflight manifest. Supply that
same --run-id, --evidence-dir and a separate --post-run-dir. The generated
post_run_requirements describes the exact command and artifact identities.
"""

import argparse
import hashlib
import json
import math
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

from phase2_clock_preflight import (
    MAX_GAP_NS,
    NS,
    RATE_LIMIT,
    SOAK_WINDOW_NS,
    STEP_LIMIT_NS,
    reference_clock,
)
from r15_linux_pool_benchmark import (
    BALANCED_ORDER,
    IMAGE,
    PG,
    WHEEL,
    compare_balanced_arms,
    verified_wheel,
)
from r15_timesync_trace_review import review_trace

ROOT = Path(__file__).resolve().parents[3]
TESTS = "apps/backend/tests/"
PYTHON = "apps/backend/.venv/bin/python"
HARNESS = (
    "phase2_clock_preflight.py",
    "r15_clock_trace.py",
    "r15_timesync_trace_review.py",
    "r15_clock_monitor.py",
    "r15_pool_inventory.py",
    "r15_linux_pool_benchmark.py",
    "r15_linux_pool_profile.py",
    "r15_linux_guard_profile.py",
    "r15_linux_pool_faults.py",
    "r15_linux_pool_recovery.py",
    "r15_linux_pool_rotation.py",
    "r15_linux_pool_blackhole.py",
    "r15_shutdown_probe.py",
    "r15_linux_sse_shutdown.py",
    "test_r15_shutdown_evidence.py",
    "test_r15_dashboard_drain.py",
    "test_r15_sse_db_recovery.py",
    "test_r15_sustained_load.py",
    "test_r15_sse_load.py",
    "test_r15_linux_balanced_gate.py",
    "phase2_soak.py",
    "test_phase2_soak_diagnostics.py",
    "r15_linux_acceptance_plan.py",
    "test_r15_linux_acceptance_plan.py",
)
REQUIRED = (
    "target-approval.txt",
    "target-inventory.txt",
    "independent-utc-review.txt",
    "host-relative.json",
    "container-relative.json",
    "host-rolling.json",
    "container-rolling.json",
    "rolling-window-review.txt",
    "prior-failure-review.txt",
)
EVIDENCE_REQUIREMENTS = {
    "target-approval.txt": "Independent target identity, approval, review reference and scope.",
    "target-inventory.txt": (
        "Distro/kernel/CPU/RAM, engine locality, host/container/DB identity, clocksource, "
        "NTP and actual pinned images/lock/wheel; differences from deployment target."
    ),
    "independent-utc-review.txt": (
        "Independent UTC reference, measurement method, timestamps, uncertainty, freshness "
        "and reviewed host/container/DB observations. No inferred UTC from relative rate."
    ),
    "host-relative.json": "Original 300s phase2_clock_preflight.py output on approved host.",
    "container-relative.json": "Original 300s output inside its approved local container.",
    "host-rolling.json": "Original 120s r15_clock_trace.py raw host trace.",
    "container-rolling.json": "Original 120s raw container trace.",
    "rolling-window-review.txt": (
        "Independent review of full 300s windows across synchronization cycles, original "
        "and rolling comparisons, exact commands, complete evidence and exit codes."
    ),
    "prior-failure-review.txt": (
        "Preserved prior failures, predetermined test sequence and disposition; "
        "no retry-to-green or reclassification of failed runs."
    ),
}
MAX_EVIDENCE = 2 * 1024 * 1024
MAX_POST_RUN_EVIDENCE = 64 * 1024 * 1024
POST_RUN_REVIEW = "post-run-independent-review.txt"
SOAK_STATUS = "soak-status.json"
SOAK_SAMPLES = "soak-samples.jsonl"
SOAK_VISIBILITY = "soak-visibility.jsonl"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def small_local_text(path):
    try:
        with Path(path).open("rb") as stream:
            return stream.read(4096).decode("ascii", errors="replace").strip()
    except OSError:
        return None


def local_environment():
    system, release = platform.system(), platform.release()
    boot = small_local_text("/proc/sys/kernel/random/boot_id") if system == "Linux" else None
    cgroups = small_local_text("/proc/1/cgroup") if system == "Linux" else None
    if system != "Linux":
        classification = "non_linux"
    elif (
        "microsoft" in release.lower()
        or "wsl" in release.lower()
        or ("WSL_DISTRO_NAME" in os.environ or "WSL_INTEROP" in os.environ)
    ):
        classification = "wsl_detected"
    elif (
        Path("/.dockerenv").exists()
        or Path("/run/.containerenv").exists()
        or (
            cgroups and any(word in cgroups for word in ("docker", "kubepods", "containerd", "lxc"))
        )
    ):
        classification = "container_detected"
    else:
        classification = "linux_candidate_only"
    return {
        "classification": classification,
        "system": system,
        "kernel": release,
        "architecture": platform.machine(),
        "cpu_count": os.cpu_count(),
        "clock_reference": reference_clock()[0],
        "clocksource": small_local_text(
            "/sys/devices/system/clocksource/clocksource0/current_clocksource"
        )
        if system == "Linux"
        else None,
        "boot_sha256": sha(boot.encode()) if boot else None,
    }


def git_local(*args):
    # No remote, no optional index write; never expose command output on failure.
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
        check=True,
    )
    return result.stdout.strip()


def current_binding():
    commit = git_local("rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise ValueError("commit unavailable")
    try:
        wheel = verified_wheel() if not sys.flags.optimize else None
    except (OSError, ValueError, KeyError, StopIteration, AssertionError):
        wheel = None
    return {
        "environment": local_environment(),
        "commit": commit,
        "clean_checkout": not git_local("status", "--porcelain", "--untracked-files=normal"),
        "sha256": {
            name: sha((ROOT / name).read_bytes())
            for name in (
                "apps/backend/uv.lock",
                "apps/backend/Dockerfile",
                "apps/backend/pyproject.toml",
                "apps/backend/src/autoaxe/entrypoints/api_server.py",
                "apps/backend/src/autoaxe/adapters/authorized_dashboard.py",
                "docs/development/PHASE_02_DEFERRED_FINAL_VALIDATION.md",
                "docs/user-guide/PHASE2_SOAK.md",
                "docs/tech-stack/bff-connection-pool.md",
                *(TESTS + name for name in HARNESS),
            )
        },
        "required_image_references": [IMAGE, PG],
        "locked_wheel_path": "apps/backend/" + WHEEL.as_posix(),
        "locked_wheel_evidence": wheel,
    }


def read_evidence(directory, name, *, limit=MAX_EVIDENCE, allow_empty=False):
    path = directory / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing regular evidence file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if (not allow_empty and not raw.strip()) or len(raw) > limit:
        raise ValueError("empty or oversized evidence")
    return raw


def decode_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid(_):
        raise ValueError("nonfinite JSON number")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)


def relative_report_ok(body):
    # Existing 300-second CLI output. Do not invent a stronger/looser threshold.
    limits = {
        "monotonic_rate_error_percent": RATE_LIMIT * 100,
        "utc_rate_error_percent": RATE_LIMIT * 100,
        "max_wall_monotonic_step_seconds": STEP_LIMIT_NS / NS,
    }
    return (
        body["reference"] == "linux_monotonic_raw"
        and body["status"] == "relative_clock_passed"
        and body["absolute_utc_verified"] is False
        and type(body["samples"]) is int
        and body["samples"] == 301
        and body["reasons"] == []
        and body["rate_limit_percent"] == RATE_LIMIT * 100
        and body["wall_step_limit_seconds"] == STEP_LIMIT_NS / NS
        and type(body["reference_seconds"]) in (float, int)
        and math.isfinite(body["reference_seconds"])
        and body["reference_seconds"] >= 300 * 0.9
        and all(
            type(body[k]) in (float, int) and math.isfinite(body[k]) and abs(body[k]) <= v
            for k, v in limits.items()
        )
        and body["max_wall_monotonic_step_seconds"] >= 0
    )


def rolling_report_ok(body):
    # Existing trace CLI permits 120s, a supplementary rolling comparison.
    # Full multi-cycle 300s evidence still needs the independent review file.
    rows = body["readings"]
    if body["reference"] != "linux_monotonic_raw" or len(rows) != 481:
        return False
    if not all(
        type(row[k]) is int
        for row in rows
        for k in (
            "reference_ns",
            "mono_ns",
            "utc_ns",
            "span_ns",
        )
    ):
        return False
    return review_trace(rows, 120)["status"] == "relative_clock_passed"


def check_bundle(directory, binding, run_id=None, *, manifest_raw=None):
    if directory.is_symlink() or not directory.is_dir():
        return ["evidence_directory_unavailable"]
    try:
        manifest = decode_json(
            read_evidence(directory, "manifest.json") if manifest_raw is None else manifest_raw
        )
        fields = set(manifest)
        if (
            fields not in ({"binding", "files"}, {"binding", "files", "run_id"})
            or manifest["binding"] != binding
        ):
            return ["evidence_binding_mismatch"]
        if run_id is not None and manifest.get("run_id") != run_id:
            return ["preflight_run_id_mismatch"]
        if set(manifest["files"]) != set(REQUIRED):
            return ["evidence_file_set_mismatch"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return ["invalid_evidence_manifest"]
    issues = []
    for name in REQUIRED:
        try:
            raw = read_evidence(directory, name)
            if sha(raw) != manifest["files"][name]:
                issues.append(name + ":digest_mismatch")
            elif name.endswith("-relative.json") and not relative_report_ok(decode_json(raw)):
                issues.append(name + ":relative_report_not_passed")
            elif name.endswith("-rolling.json") and not rolling_report_ok(decode_json(raw)):
                issues.append(name + ":rolling_review_not_passed")
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            RecursionError,
            OverflowError,
        ):
            issues.append(name + ":invalid_or_missing")
    return issues


def command_plan(run_id):
    def python(file, *args, env=None, executable=PYTHON):
        return {"argv": [executable, TESTS + file, *args], "env": env or {}}

    def strict_pytest(file, opt_in):
        return {
            "argv": [
                PYTHON,
                "-m",
                "pytest",
                TESTS + file,
                "-m",
                "integration",
                "-q",
                "-s",
                "--tb=short",
            ],
            "env": {opt_in: "1", "AUTOAXE_R15_STRICT_SHUTDOWN": "1"},
        }

    def container(file, seconds):
        return {
            "argv": [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--pids-limit",
                "32",
                "--memory",
                "128m",
                "--cpus",
                "0.5",
                "--mount",
                "type=bind,source=<absolute-checkout>/apps/backend/tests,target=/fixture,readonly",
                "--entrypoint",
                "/app/.venv/bin/python",
                IMAGE,
                "/fixture/" + file,
                "--seconds",
                seconds,
            ],
            "env": {},
        }

    return {
        "P2-DEFER-01": {
            "commands": [
                python("phase2_clock_preflight.py", "--seconds", "300"),
                container("phase2_clock_preflight.py", "300"),
                python("r15_clock_trace.py", "--seconds", "120"),
                container("r15_clock_trace.py", "120"),
                python("r15_timesync_trace_review.py", "<recorded-trace.json>", "--seconds", "120"),
            ],
            "requires": (
                "Separately approved Linux host, independent host/container/DB UTC and freshness; "
                "inventory including engine placement, clocksource and NTP. Capture original "
                "outputs/exit codes. Multi-sync-cycle 300s windows and rolling review; "
                "120s traces supplement but do not replace them."
            ),
        },
        "P2-DEFER-02": {
            "commands": [
                python(
                    "r15_linux_pool_benchmark.py",
                    "--inventory-profile",
                    env={"AUTOAXE_R15_LINUX_POOL": "1"},
                )
            ],
            "requires": (
                "DEFER-01 reviewed; local pinned images and exact locked wheel; "
                "inventory mode is diagnostic only."
            ),
        },
        "P2-DEFER-03": {
            "commands": [
                python(
                    "r15_linux_pool_benchmark.py", "--balanced", env={"AUTOAXE_R15_LINUX_POOL": "1"}
                )
            ],
            "requires": (
                "Qualified target, unchanged locked runtime, original ABBA work counts, both "
                "matched pair gates and clock/result reports, R15_POOL_BALANCED_COMPARISON "
                "and original exit code. A numeric pass requires independent review. "
                "Preserve failures; no retry-to-green."
            ),
        },
        "P2-DEFER-04": {
            "commands": [
                python(
                    "r15_linux_pool_" + case + ".py", env={"AUTOAXE_R15_POOL_" + case.upper(): "1"}
                )
                for case in ("faults", "recovery", "rotation", "blackhole")
            ]
            + [
                python("r15_linux_sse_shutdown.py", env={"AUTOAXE_R15_LINUX_SSE_SHUTDOWN": "1"}),
                strict_pytest("test_r15_sse_db_recovery.py", "AUTOAXE_R15_SUSTAINED_RECOVERY"),
                strict_pytest("test_r15_sustained_load.py", "AUTOAXE_R15_SUSTAINED"),
                python(
                    "r15_linux_sse_shutdown.py",
                    "--idle-peer",
                    env={"AUTOAXE_R15_LINUX_SSE_SHUTDOWN": "1"},
                ),
            ],
            "requires": (
                "Scoped smoke and bounded sustained tests only; preserve original stdout "
                "R15_SHUTDOWN_RESULT with strict clean shutdown, zero tasks/connections, "
                "and pytest exit code with actual passed test (not skipped). "
                "Cooperating and idle-open peer shutdown cases. Packet-level partition, "
                "HTTP-disconnect/whole request, "
                "rebuilt image/CI, long load, operating ingress/rotation/SEC require additional "
                "independently approved verification. ACKing relay is not packet partition."
            ),
        },
        "P2-DEFER-05": {
            "commands": [python("phase2_soak.py", "--run-id", run_id, "--seconds", "86400")],
            "requires": (
                "Unique unused run ID; full 24h, actual monotonic/UTC and original "
                "counts/cadence/ledger/cleanup, sticky setup-through-cleanup clock evidence, "
                "strict shutdown and final ledger only after successful cleanup. "
                "Require soak_passed, not merely exit zero. "
                "No smoke or shortened deadline substitution."
            ),
        },
        "P2-DEFER-06": {
            "commands": [],
            "requires": (
                "Manual integrated verdict against original FR/SEC/source/rights/CI/operating "
                "and all deferred gates; no automatic authorization or final completion."
            ),
        },
    }


def post_run_requirements(run_id):
    commands = []
    for gate, details in command_plan(run_id).items():
        if gate in ("P2-DEFER-01", "P2-DEFER-06"):
            continue
        for index, command in enumerate(details["commands"], 1):
            identity = f"{gate}-{index:02}"
            commands.append(
                {
                    "id": identity,
                    **command,
                    "stdout": identity + ".stdout.txt",
                    "stderr": identity + ".stderr.txt",
                }
            )
    files = [POST_RUN_REVIEW, SOAK_STATUS, SOAK_SAMPLES]
    files.extend(command[stream] for command in commands for stream in ("stdout", "stderr"))
    return {
        "manifest_fields": ["binding", "run_id", "preflight_manifest_sha256", "commands", "files"],
        "preflight_manifest_run_id": run_id,
        "commands": commands,
        "required_files": files,
        "conditional_files": {
            SOAK_VISIBILITY: "Original visibility.jsonl if soak recorded PIT visibility waits."
        },
        "soak_artifact_origin": ".phase2-soak/" + run_id,
        "manifest_instructions": (
            "Record each exact command in order with integer exit_code, retaining both original "
            "streams (stderr may be empty); map every artifact name to SHA256. Record status.json "
            "and samples.jsonl from the same soak run. Review additional operating/platform/SEC "
            "and failure evidence independently. This is not authenticated provenance."
        ),
    }


def marked_reports(raw, marker):
    prefix = marker.encode() + b" "
    return [
        decode_json(line[len(prefix) :]) for line in raw.splitlines() if line.startswith(prefix)
    ]


def one_report(raw, marker):
    reports = marked_reports(raw, marker)
    if len(reports) != 1 or not isinstance(reports[0], dict):
        raise ValueError("missing or duplicate result")
    return reports[0]


def strict_shutdown_ok(body):
    return (
        body["schema_version"] == 1
        and body["strict"] is True
        and body["wait_status"] == "completed"
        and body["serve_task_completed"] is True
        and body["force_exit"] is False
        and body["clean_shutdown"] is True
        and type(body["connections"]) is int
        and type(body["tasks"]) is int
        and body["connections"] == body["tasks"] == 0
        and isinstance(body["asyncio_active"], list)
        and bool(body["asyncio_active"])
        and all(n is None or (type(n) is int and n == 0) for n in body["asyncio_active"])
    )


def nonnegative_bounded(value, maximum):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum


def arm_clock_ok(clock):
    work = clock["workload"]
    return (
        clock["reference"] == "linux_monotonic_raw"
        and clock["status"] == "relative_clock_passed"
        and clock["absolute_utc_verified"] is False
        and clock["failure"] is None
        and type(clock["rate_windows"]) is int
        and clock["rate_windows"] >= 1
        and all(
            nonnegative_bounded(clock[k], limit)
            for k, limit in (
                ("max_wall_monotonic_step_seconds", STEP_LIMIT_NS / NS),
                ("max_reference_gap_seconds", MAX_GAP_NS / NS),
                ("max_abs_monotonic_rate_error_percent", RATE_LIMIT * 100),
                ("max_abs_utc_rate_error_percent", RATE_LIMIT * 100),
            )
        )
        and type(work["reference_seconds"]) in (int, float)
        and math.isfinite(work["reference_seconds"])
        and work["reference_seconds"] >= SOAK_WINDOW_NS / NS * (1 - RATE_LIMIT)
        and all(
            type(work[k]) in (int, float)
            and math.isfinite(work[k])
            and abs(work[k]) <= RATE_LIMIT * 100
            for k in ("monotonic_rate_error_percent", "utc_rate_error_percent")
        )
    )


def pool_stdout_ok(raw, binding, *, inventory):
    from r15_pool_inventory import verify_inventory

    order = ("pooled",) if inventory else BALANCED_ORDER
    mode = "inventory-profile" if inventory else "official"
    if (
        sys.flags.optimize
        or one_report(raw, "R15_POOL_WHEEL") != binding["locked_wheel_evidence"]
        or one_report(raw, "R15_POOL_MODE")["mode"]
        != ("inventory-profile" if inventory else "balanced")
        or marked_reports(raw, "R15_POOL_CLOCK_FAULT")
    ):
        return False
    results = marked_reports(raw, "R15_POOL_RESULT")
    clocks = marked_reports(raw, "R15_POOL_CLOCK")
    exits = marked_reports(raw, "R15_POOL_ARM_EXIT")
    if not len(results) == len(clocks) == len(exits) == len(order):
        return False
    for index, (arm, result, clock, exit_report) in enumerate(
        zip(order, results, clocks, exits, strict=True), 1
    ):
        if (
            result["arm"] != arm
            or result["mode"] != mode
            or result["passed"] is not True
            or clock["arm"] != arm
            or clock["index"] != index
            or not arm_clock_ok(clock)
            or exit_report != {"arm": arm, "index": index, "exit_code": 0}
        ):
            return False
    if inventory:
        verify_inventory(results[0])
        return True
    comparison = compare_balanced_arms(results)
    return (
        comparison["status"] == "REVIEW_REQUIRED"
        and one_report(raw, "R15_POOL_BALANCED_COMPARISON") == comparison
    )


def fault_stdout_ok(raw, index, binding):
    marker = ("FAULT", "RECOVERY", "ROTATION", "BLACKHOLE")[index - 1]
    report = one_report(raw, f"R15_{marker}_RESULT")
    if (
        one_report(raw, f"R15_{marker}_WHEEL") != binding["locked_wheel_evidence"]
        or report["db_sessions"] != 0
        or report["permits"] != 8
        or report["fallback_attempts"] != 0
        or report["cases"] != (6, 5, 5, 4)[index - 1]
    ):
        return False
    if index == 4:
        return (
            report["diagnostic_completed"] is True
            and report["autonomous_deadline_passed"] is True
            and report["explicit_rescue_required"] is False
            and report["relay_tasks"] == 0
            and one_report(raw, "R15_BLACKHOLE_HOST")["server_statement_timeout_count"] >= 1
        )
    return (
        report["passed"] is True
        and (index != 2 or report["relay_tasks"] == 0)
        and (index != 3 or report["production_fence_verified"] is False)
    )


def shutdown_stdout_ok(raw, index, binding):
    reports = marked_reports(raw, "R15_SHUTDOWN_RESULT")
    if not reports or not all(strict_shutdown_ok(report) for report in reports):
        return False
    if index in (5, 8):
        drains = marked_reports(raw, "R15_LINUX_SSE_DRAIN")
        entries = marked_reports(raw, "R15_LINUX_SSE_DRAIN_ENTRY")
        return (
            one_report(raw, "R15_SHUTDOWN_WHEEL") == binding["locked_wheel_evidence"]
            and one_report(raw, "R15_SHUTDOWN_HOST")
            == {"fixture_removed": True, "formal_acceptance": False}
            and len(reports) == len(drains) == len(entries) == 2
            and all(
                row["active_streams"] == 8
                and type(row["counts"][0]) is int
                and row["counts"][0] >= 8
                and row["counts"][1] == 8
                for row in entries
            )
            and [row["mode"] for row in drains] == ["direct", "pool_fixture"]
            and all(
                row["streams_drained"] == row["concurrent_rest"] == row["returned_permits"] == 8
                and row["runtime_sessions"] == 0
                and row["peer_mode"] == ("idle_open" if index == 8 else "cooperating")
                and row["clients_observed_eof"] == (8 if index == 8 else 0)
                and row["lifespan_closed"] is True
                and row["formal_acceptance"] is False
                for row in drains
            )
        )
    # Each pinned pytest file has one integration test. Exit 0 alone also allows
    # a skipped test; require the original passing summary and strict report.
    summaries = [
        line
        for line in raw.decode("utf-8").splitlines()
        if re.fullmatch(
            r"(?:=+ )?1 passed(?:, [0-9]+ warnings?)? in [0-9.]+s(?: \([^\n]+\))?(?: =+)?",
            line.strip(),
        )
    ]
    if len(summaries) != 1:
        return False
    if index == 6:
        pair = one_report(raw, "R15_SUSTAINED_PAIR")
        return (
            pair["cycles"] == len(pair["samples"]) == 8
            and [row["cycle"] for row in pair["samples"]] == list(range(1, 9))
            and not marked_reports(raw, "R15_SUSTAINED_RESULT")
        )
    result = one_report(raw, "R15_SUSTAINED_RESULT")
    seed = one_report(raw, "R15_SUSTAINED_SEED")
    return (
        seed["rows"] == 1260
        and seed["pre_acquisition_pit_rows"] == 0
        and result["target_seconds"] == 60
        and result["rest_readers"] == result["streams"] == result["returned_permits"] == 8
        and result["independent_writers"] == 3
        and result["ninth_status"] == 503
        and result["final_runtime_connections"] == 0
        and not marked_reports(raw, "R15_SUSTAINED_PAIR")
    )


def soak_stdout_ok(raw, status, samples, visibility, binding, run_id):
    from phase2_soak import PIZZA, RATIO, TOSS

    lines = raw.splitlines()
    if not lines or decode_json(lines[-1]) != status:
        return False
    calls = status["calls"]
    shutdown = status["shutdown_evidence"]
    rows = [decode_json(row) for row in samples.splitlines()]
    waits = status.get("pit_visibility_waits", 0)
    return (
        status["run_id"] == run_id
        and status["code_commit"] == binding["commit"]
        and status["status"] == status["pre_cleanup_outcome"] == "soak_passed"
        and status["target_seconds"] == 86400
        and status["deadline"] is None
        and status["smoke"] is False
        and status["trace_connections"] is False
        and status["server_connection_evidence_enabled"] is False
        and status["cleanup_errors"] == []
        and bool(status["final_ledger"])
        and status["final_ledger"] == status["pre_acceptance_ledger"]
        and all(
            type(status[key]) in (int, float)
            and math.isfinite(status[key])
            and status[key] >= 86400
            for key in ("acceptance_monotonic_seconds", "acceptance_utc_seconds")
        )
        and type(status["samples"]) is int
        and status["samples"] == status["sse_probes"] == len(rows) >= 1400
        and all(
            nonnegative_bounded(row["elapsed_seconds"], status["elapsed_seconds"])
            and type(row["resources"]["connections"]) is int
            and 0 <= row["resources"]["connections"] <= 20
            and row["resources"]["idle_tx"] == row["resources"]["lock_waiters"] == 0
            and bool(row["ledger"])
            and bool(row["calls"])
            for row in rows
        )
        and all(
            a["elapsed_seconds"] < b["elapsed_seconds"]
            for a, b in zip(rows, rows[1:], strict=False)
        )
        and all(
            type(calls[key]) is int and calls[key] >= count
            for key, count in ((RATIO, 270), (PIZZA, 270), (TOSS, 90))
        )
        and status["worker_restarts"] == status["db_restarts"] == 1
        and status["cooldown_recovered"] is True
        and status["clock_monitor"]["status"] == "monitoring"
        and status["clock_monitor"]["reference"] == "linux_monotonic_raw"
        and status["clock_monitor"]["stage"] == "cleanup_complete"
        and strict_shutdown_ok(shutdown)
        and shutdown["returned_permits"] == 8
        and shutdown["runtime_sessions"] == 0
        and shutdown["resources_returned"] is True
        and type(waits) is int
        and waits >= 0
        and (
            (waits == 0 and visibility is None)
            or (
                visibility is not None
                and waits == len(visibility.splitlines()) > 0
                and all(
                    isinstance(decode_json(row), list) and decode_json(row)
                    for row in visibility.splitlines()
                )
            )
        )
    )


def check_post_run(directory, binding, run_id, preflight_manifest_raw):
    if directory.is_symlink() or not directory.is_dir():
        return ["post_run_directory_unavailable"]
    spec = post_run_requirements(run_id)
    try:
        manifest = decode_json(read_evidence(directory, "manifest.json"))
        if (
            set(manifest) != set(spec["manifest_fields"])
            or manifest["binding"] != binding
            or manifest["run_id"] != run_id
            or manifest["preflight_manifest_sha256"] != sha(preflight_manifest_raw)
        ):
            return ["post_run_binding_mismatch"]
        commands = manifest["commands"]
        if not isinstance(commands, list) or len(commands) != len(spec["commands"]):
            return ["post_run_command_set_mismatch"]
        for actual, expected in zip(commands, spec["commands"], strict=True):
            if (
                not isinstance(actual, dict)
                or set(actual) != set(expected) | {"exit_code"}
                or {k: actual[k] for k in expected} != expected
                or type(actual["exit_code"]) is not int
            ):
                return ["post_run_command_set_mismatch"]
        files = manifest["files"]
        required = set(spec["required_files"])
        if not isinstance(files, dict) or set(files) not in (
            required,
            required | {SOAK_VISIBILITY},
        ):
            return ["post_run_file_set_mismatch"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return ["invalid_post_run_manifest"]
    issues = []

    # Keep only the soak artifacts and one command's output in memory at a time.
    def verified(name):
        raw = read_evidence(
            directory, name, limit=MAX_POST_RUN_EVIDENCE, allow_empty=name.endswith(".stderr.txt")
        )
        if sha(raw) != files[name]:
            raise ValueError("digest mismatch")
        return raw

    try:
        verified(POST_RUN_REVIEW)
        status = decode_json(verified(SOAK_STATUS))
        samples = verified(SOAK_SAMPLES)
        visibility = verified(SOAK_VISIBILITY) if SOAK_VISIBILITY in files else None
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return ["post_run_artifact_invalid_or_missing"]
    for command in commands:
        identity = command["id"]
        try:
            raw = verified(command["stdout"])
            verified(command["stderr"])
            if command["exit_code"] != 0:
                issues.append(identity + ":nonzero_exit")
                continue
            index = int(identity[-2:])
            gate = identity[:11]
            if gate == "P2-DEFER-02":
                ok = pool_stdout_ok(raw, binding, inventory=True)
            elif gate == "P2-DEFER-03":
                ok = pool_stdout_ok(raw, binding, inventory=False)
            elif gate == "P2-DEFER-04":
                ok = (
                    fault_stdout_ok(raw, index, binding)
                    if index <= 4
                    else shutdown_stdout_ok(raw, index, binding)
                )
            else:
                ok = soak_stdout_ok(raw, status, samples, visibility, binding, run_id)
            if not ok:
                issues.append(identity + ":result_not_reviewable")
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            RecursionError,
            OverflowError,
            AttributeError,
            AssertionError,
        ):
            issues.append(identity + ":artifact_invalid_or_missing")
    return issues


def assess(binding, directory=None, post_run=None, *, run_id="p2-final-001"):
    environment = binding["environment"]
    issues = []
    if environment["classification"] != "linux_candidate_only":
        issues.append("local_environment_not_linux_host_candidate")
    if environment["clock_reference"] != "linux_monotonic_raw" or not environment["boot_sha256"]:
        issues.append("local_clock_or_boot_identity_unavailable")
    if not binding["clean_checkout"]:
        issues.append("checkout_not_clean")
    if not binding.get("locked_wheel_evidence"):
        issues.append("locked_wheel_not_verified")
    if directory is None:
        issues.append("independent_evidence_bundle_required")
    elif post_run is not None:
        try:
            if directory.is_symlink() or not directory.is_dir():
                raise ValueError("invalid preflight directory")
            if directory.resolve() == post_run.resolve():
                raise ValueError("evidence directories must differ")
            manifest_raw = read_evidence(directory, "manifest.json")
            preflight_issues = check_bundle(directory, binding, run_id, manifest_raw=manifest_raw)
            issues.extend(preflight_issues)
            if not preflight_issues:
                issues.extend(check_post_run(post_run, binding, run_id, manifest_raw))
        except (OSError, ValueError, RuntimeError):
            issues.append("invalid_preflight_for_post_run")
    else:
        issues.extend(check_bundle(directory, binding))
    return {
        "status": "BLOCKED" if issues else "EVIDENCE_PRESENT_REVIEW_REQUIRED",
        "issues": issues,
        "execution_authorized": False,
        "acceptance_verified": False,
        "absolute_utc_verified": False,
        "post_run_evidence_review_required": post_run is not None and not issues,
        "binding": binding,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path)
    parser.add_argument("--post-run-dir", type=Path)
    parser.add_argument("--run-id", default="p2-final-001")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", args.run_id):
        parser.error("invalid soak run ID")
    try:
        result = assess(current_binding(), args.evidence_dir, args.post_run_dir, run_id=args.run_id)
    except (OSError, ValueError, subprocess.SubprocessError):
        result = {
            "status": "BLOCKED",
            "issues": ["local_binding_unavailable"],
            "execution_authorized": False,
            "acceptance_verified": False,
            "absolute_utc_verified": False,
        }
    result.update(
        required_evidence=list(REQUIRED),
        evidence_requirements=EVIDENCE_REQUIREMENTS,
        commands=command_plan(args.run_id),
        post_run_requirements=post_run_requirements(args.run_id),
        note=(
            "Offline only. Commands are a plan for a separately approved target, not instructions "
            "to run here. Evidence files and hashes do not authenticate source, independent UTC, "
            "freshness, or approval. Review originals and exit codes before executing any gate. "
            "Post-run intake checks scoped harness evidence only; DEFER-06 remains manual."
        ),
    )
    print(json.dumps(result, sort_keys=True, indent=2))
    return 2 if result["status"] == "BLOCKED" else 3


if __name__ == "__main__":
    sys.exit(main())
