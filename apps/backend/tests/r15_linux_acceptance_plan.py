"""Offline P2-DEFER-01..06 evidence intake and command plan; never runs acceptance.

Run from the intended local checkout, initially without --evidence-dir to obtain
the binding. On a separately approved Linux target, preserve independently
reviewed evidence outside Git. manifest.json must contain {binding, files},
where files maps the fixed filenames below to their SHA256 digests. Hashes bind
bytes, not the truth, freshness or authorization of observations. Even a complete
bundle requires independent human review. Exit 2 blocked, 3 review required.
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

from phase2_clock_preflight import NS, RATE_LIMIT, STEP_LIMIT_NS, reference_clock
from r15_linux_pool_benchmark import IMAGE, PG, WHEEL, verified_wheel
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
    "test_r15_sse_db_recovery.py",
    "test_r15_sustained_load.py",
    "test_r15_sse_load.py",
    "test_r15_linux_balanced_gate.py",
    "phase2_soak.py",
    "test_phase2_soak_diagnostics.py",
    "r15_linux_acceptance_plan.py",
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


def read_evidence(directory, name):
    path = directory / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing regular evidence file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_EVIDENCE + 1)
    if not raw.strip() or len(raw) > MAX_EVIDENCE:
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


def check_bundle(directory, binding):
    if directory.is_symlink() or not directory.is_dir():
        return ["evidence_directory_unavailable"]
    try:
        manifest = decode_json(read_evidence(directory, "manifest.json"))
        if set(manifest) != {"binding", "files"} or manifest["binding"] != binding:
            return ["evidence_binding_mismatch"]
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
            ],
            "requires": (
                "Scoped smoke and bounded sustained tests only; preserve original stdout "
                "R15_SHUTDOWN_RESULT with strict clean shutdown, zero tasks/connections, "
                "and pytest exit code with actual passed test (not skipped). "
                "Packet-level partition, HTTP-disconnect/whole request, "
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


def assess(binding, directory=None):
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
    else:
        issues.extend(check_bundle(directory, binding))
    return {
        "status": "BLOCKED" if issues else "EVIDENCE_PRESENT_REVIEW_REQUIRED",
        "issues": issues,
        "execution_authorized": False,
        "acceptance_verified": False,
        "absolute_utc_verified": False,
        "binding": binding,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path)
    parser.add_argument("--run-id", default="p2-final-001")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", args.run_id):
        parser.error("invalid soak run ID")
    try:
        result = assess(current_binding(), args.evidence_dir)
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
        note=(
            "Offline only. Commands are a plan for a separately approved target, not instructions "
            "to run here. Evidence files and hashes do not authenticate source, independent UTC, "
            "freshness, or approval. Review originals and exit codes before executing any gate."
        ),
    )
    print(json.dumps(result, sort_keys=True, indent=2))
    return 2 if result["status"] == "BLOCKED" else 3


if __name__ == "__main__":
    sys.exit(main())
