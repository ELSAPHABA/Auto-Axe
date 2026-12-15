"""No timed workload, Docker, network or real qualification evidence."""

import copy
import json
import subprocess
import sys

import pytest
import r15_linux_acceptance_plan as plan
import r15_linux_pool_benchmark as bench
from phase2_soak import PIZZA, RATIO, TOSS
from test_r15_linux_balanced_gate import arms


def fake_binding():
    return {
        "environment": {
            "classification": "linux_candidate_only",
            "clock_reference": "linux_monotonic_raw",
            "boot_sha256": "a" * 64,
        },
        "commit": "b" * 40,
        "clean_checkout": True,
        "sha256": {"apps/backend/uv.lock": "c" * 64},
        "locked_wheel_evidence": {"version": "3.3.4", "sha256": "e" * 64, "bytes": 1},
    }


def bundle(tmp_path, binding):
    report = {
        "reference": "linux_monotonic_raw",
        "status": "relative_clock_passed",
        "absolute_utc_verified": False,
        "samples": 301,
        "reasons": [],
        "rate_limit_percent": 0.5,
        "wall_step_limit_seconds": 0.25,
        "reference_seconds": 300,
        "monotonic_rate_error_percent": 0,
        "utc_rate_error_percent": 0,
        "max_wall_monotonic_step_seconds": 0,
    }
    trace = {
        "reference": "linux_monotonic_raw",
        "readings": [
            {
                "reference_ns": i * 250_000_000,
                "mono_ns": i * 250_000_000,
                "utc_ns": 1_700_000_000_000_000_000 + i * 250_000_000,
                "span_ns": 0,
            }
            for i in range(481)
        ],
    }
    for name in plan.REQUIRED:
        payload = (
            json.dumps(report)
            if name.endswith("-relative.json")
            else json.dumps(trace)
            if name.endswith("-rolling.json")
            else "SYNTHETIC fixture only; no actual approval or clock evidence"
        )
        (tmp_path / name).write_text(payload, encoding="utf-8")
    manifest = {
        "binding": binding,
        "files": {name: plan.sha((tmp_path / name).read_bytes()) for name in plan.REQUIRED},
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def assert_no_acceptance(result):
    assert result["execution_authorized"] is False
    assert result["acceptance_verified"] is False
    assert result["absolute_utc_verified"] is False


@pytest.mark.parametrize("kind", ["non_linux", "wsl_detected", "container_detected"])
def test_environment_cannot_be_qualified_by_a_bundle(tmp_path, kind):
    binding = fake_binding()
    binding["environment"]["classification"] = kind
    bundle(tmp_path, binding)
    result = plan.assess(binding, tmp_path)
    assert result["status"] == "BLOCKED"
    assert "local_environment_not_linux_host_candidate" in result["issues"]
    assert_no_acceptance(result)


def test_candidate_without_independent_evidence_is_blocked():
    result = plan.assess(fake_binding())
    assert result["status"] == "BLOCKED"
    assert result["issues"] == ["independent_evidence_bundle_required"]
    assert_no_acceptance(result)


def test_complete_bundle_only_requests_review_and_binds_checkout_and_boot(tmp_path):
    binding = fake_binding()
    bundle(tmp_path, binding)
    result = plan.assess(binding, tmp_path)
    assert result["status"] == "EVIDENCE_PRESENT_REVIEW_REQUIRED"
    assert not result["issues"]
    assert_no_acceptance(result)
    for key in ("commit", "clean_checkout", "sha256", "environment", "locked_wheel_evidence"):
        changed = copy.deepcopy(binding)
        changed[key] = (
            None
            if key != "environment"
            else dict(
                binding[key],
                boot_sha256="d" * 64,
            )
        )
        result = plan.assess(changed, tmp_path)
        assert result["status"] == "BLOCKED"
        assert "evidence_binding_mismatch" in result["issues"]
        assert_no_acceptance(result)


def test_missing_locked_wheel_blocks_even_with_matching_bundle(tmp_path):
    binding = fake_binding()
    binding["locked_wheel_evidence"] = None
    bundle(tmp_path, binding)
    result = plan.assess(binding, tmp_path)
    assert result["status"] == "BLOCKED"
    assert result["issues"] == ["locked_wheel_not_verified"]
    assert_no_acceptance(result)


def test_missing_and_tampered_independent_utc_files_block(tmp_path):
    binding = fake_binding()
    bundle(tmp_path, binding)
    evidence = tmp_path / "independent-utc-review.txt"
    evidence.write_text("changed evidence", encoding="utf-8")
    assert "independent-utc-review.txt:digest_mismatch" in plan.assess(binding, tmp_path)["issues"]
    evidence.unlink()
    assert (
        "independent-utc-review.txt:invalid_or_missing" in plan.assess(binding, tmp_path)["issues"]
    )


@pytest.mark.parametrize(
    ("name", "field", "value"),
    [
        ("host-relative.json", "absolute_utc_verified", True),
        ("container-relative.json", "samples", 121),
        ("host-relative.json", "utc_rate_error_percent", 0.500001),
        ("host-relative.json", "max_wall_monotonic_step_seconds", 0.250001),
        ("container-relative.json", "reference", "windows_perf_counter"),
        ("host-relative.json", "status", "relative_clock_failed"),
    ],
)
def test_hash_consistent_but_failed_relative_evidence_blocks(tmp_path, name, field, value):
    binding = fake_binding()
    manifest = bundle(tmp_path, binding)
    raw = json.loads((tmp_path / name).read_bytes())
    raw[field] = value
    data = json.dumps(raw).encode()
    (tmp_path / name).write_bytes(data)
    manifest["files"][name] = plan.sha(data)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    result = plan.assess(binding, tmp_path)
    assert result["status"] == "BLOCKED"
    assert name + ":relative_report_not_passed" in result["issues"]


def test_rolling_recomputed_from_raw_even_if_manifest_matches(tmp_path):
    binding = fake_binding()
    manifest = bundle(tmp_path, binding)
    name = "container-rolling.json"
    trace = json.loads((tmp_path / name).read_bytes())
    trace["readings"][200]["utc_ns"] += 1_000_000_000
    trace["summary"] = {"status": "relative_clock_passed"}
    data = json.dumps(trace).encode()
    (tmp_path / name).write_bytes(data)
    manifest["files"][name] = plan.sha(data)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert name + ":rolling_review_not_passed" in plan.assess(binding, tmp_path)["issues"]


def test_plan_contains_existing_harness_modes_only():
    commands = plan.command_plan("unique-run")
    assert set(commands) == {f"P2-DEFER-{i:02}" for i in range(1, 7)}
    assert commands["P2-DEFER-02"]["commands"][0]["argv"][-1] == "--inventory-profile"
    assert commands["P2-DEFER-03"]["commands"][0]["argv"][-1] == "--balanced"
    assert commands["P2-DEFER-05"]["commands"][0]["argv"][-4:] == [
        "--run-id",
        "unique-run",
        "--seconds",
        "86400",
    ]
    assert not commands["P2-DEFER-06"]["commands"]
    for gate in commands.values():
        for command in gate["commands"]:
            if command["argv"][0] == "docker":
                assert command["argv"][1:6] == ["run", "--rm", "--pull", "never", "--network"]
                assert "none" in command["argv"] and "--read-only" in command["argv"]
                assert command["env"] == {}
            else:
                argv = command["argv"]
                script = argv[3] if argv[1:3] == ["-m", "pytest"] else argv[1]
                assert (plan.ROOT / script).is_file()


def test_strict_shutdown_commands_and_soak_harness_are_pinned():
    commands = plan.command_plan("unique-run")["P2-DEFER-04"]["commands"]
    assert commands[-4]["env"] == {"AUTOAXE_R15_LINUX_SSE_SHUTDOWN": "1"}
    assert commands[-1]["env"] == {"AUTOAXE_R15_LINUX_SSE_SHUTDOWN": "1"}
    assert commands[-1]["argv"][-1] == "--idle-peer"
    for command, opt_in in zip(
        commands[-3:-1], ("AUTOAXE_R15_SUSTAINED_RECOVERY", "AUTOAXE_R15_SUSTAINED"), strict=True
    ):
        assert command["argv"][1:3] == ["-m", "pytest"]
        assert command["argv"][4:] == ["-m", "integration", "-q", "-s", "--tb=short"]
        assert command["env"] == {opt_in: "1", "AUTOAXE_R15_STRICT_SHUTDOWN": "1"}
        assert command["argv"][3].removeprefix(plan.TESTS) in plan.HARNESS
    for name in (
        "r15_shutdown_probe.py",
        "r15_linux_sse_shutdown.py",
        "test_r15_shutdown_evidence.py",
        "test_r15_sse_load.py",
        "test_r15_linux_balanced_gate.py",
        "phase2_soak.py",
        "test_phase2_soak_diagnostics.py",
    ):
        assert name in plan.HARNESS
        assert (plan.ROOT / plan.TESTS / name).is_file()
    assert "soak_passed" in plan.command_plan("unique-run")["P2-DEFER-05"]["requires"]


def test_cli_read_only_returns_blocked_and_json_without_bundle():
    result = subprocess.run(
        [sys.executable, str(plan.ROOT / plan.TESTS / "r15_linux_acceptance_plan.py")],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 2
    report = json.loads(result.stdout)
    assert report["status"] == "BLOCKED"
    assert "independent_evidence_bundle_required" in report["issues"]
    assert_no_acceptance(report)


def test_post_run_requires_complete_original_evidence(tmp_path):
    binding = fake_binding()
    preflight = tmp_path / "preflight"
    post_run = tmp_path / "post-run"
    preflight.mkdir()
    post_run.mkdir()
    manifest = bundle(preflight, binding)
    manifest["run_id"] = "qualified-001"
    (preflight / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    result = plan.assess(binding, preflight, post_run, run_id="qualified-001")
    assert result["status"] == "BLOCKED"
    assert "invalid_post_run_manifest" in result["issues"]
    assert_no_acceptance(result)


def marked(marker, value):
    return (marker + " " + json.dumps(value) + "\n").encode()


def pool_output(binding, *, inventory=False):
    results = arms()
    if inventory:
        results = [results[1]]
        results[0]["mode"] = "inventory-profile"
        roles = {
            role: {"pool_min": 1, "pool_max": 4, "pool_size": 1, "pool_available": 1}
            for role in ("identity", "market_read")
        }
        results[0]["inventory_profile"] = {
            "omitted": 0,
            "request_count": 480,
            "markers": {"admission": 0, "workload": 1, "drain": 61, "end": 62},
            "samples": [
                {"phase": "admission" if i == 0 else "workload", "t": i, "roles": roles}
                for i in range(45)
            ],
            "bins": {
                lane: {
                    key: {"n": 120}
                    for key in ("before_first_full", "after_first_full", "first_10s", "after_10s")
                }
                for lane in ("http.snapshot", "http.history")
            },
        }
    raw = marked("R15_POOL_WHEEL", binding["locked_wheel_evidence"])
    raw += marked("R15_POOL_MODE", {"mode": "inventory-profile" if inventory else "balanced"})
    for index, result in enumerate(results, 1):
        raw += marked("R15_POOL_RESULT", result)
        raw += marked(
            "R15_POOL_CLOCK",
            {
                "arm": result["arm"],
                "index": index,
                "reference": "linux_monotonic_raw",
                "status": "relative_clock_passed",
                "absolute_utc_verified": False,
                "failure": None,
                "rate_windows": 1,
                "max_wall_monotonic_step_seconds": 0,
                "max_reference_gap_seconds": 0.1,
                "max_abs_monotonic_rate_error_percent": 0,
                "max_abs_utc_rate_error_percent": 0,
                "workload": {
                    "reference_seconds": 60,
                    "monotonic_seconds": 60,
                    "utc_seconds": 60,
                    "monotonic_rate_error_percent": 0,
                    "utc_rate_error_percent": 0,
                },
            },
        )
        raw += marked("R15_POOL_ARM_EXIT", {"arm": result["arm"], "index": index, "exit_code": 0})
    if not inventory:
        raw += marked("R15_POOL_BALANCED_COMPARISON", bench.compare_balanced_arms(results))
    return raw


def post_run_bundle(tmp_path, binding, run_id="qualified-001"):
    preflight = tmp_path / "preflight"
    post = tmp_path / "post-run"
    preflight.mkdir()
    post.mkdir()
    manifest = bundle(preflight, binding)
    manifest["run_id"] = run_id
    preflight_raw = json.dumps(manifest).encode()
    (preflight / "manifest.json").write_bytes(preflight_raw)

    shutdown = arms()[0]["strict_shutdown"]
    status = {
        "run_id": run_id,
        "code_commit": binding["commit"],
        "status": "soak_passed",
        "pre_cleanup_outcome": "soak_passed",
        "target_seconds": 86400,
        "deadline": None,
        "smoke": False,
        "trace_connections": False,
        "server_connection_evidence_enabled": False,
        "cleanup_errors": [],
        "final_ledger": {"fixture": 1},
        "pre_acceptance_ledger": {"fixture": 1},
        "acceptance_monotonic_seconds": 86400,
        "acceptance_utc_seconds": 86400,
        "elapsed_seconds": 86401,
        "samples": 1400,
        "sse_probes": 1400,
        "calls": {RATIO: 270, PIZZA: 270, TOSS: 90},
        "worker_restarts": 1,
        "db_restarts": 1,
        "cooldown_recovered": True,
        "clock_monitor": {
            "status": "monitoring",
            "reference": "linux_monotonic_raw",
            "stage": "cleanup_complete",
        },
        "shutdown_evidence": {
            **shutdown,
            "returned_permits": 8,
            "runtime_sessions": 0,
            "resources_returned": True,
        },
    }
    artifacts = {
        plan.POST_RUN_REVIEW: b"SYNTHETIC review fixture; no actual approval",
        plan.SOAK_STATUS: json.dumps(status, indent=2).encode(),
        plan.SOAK_SAMPLES: b"".join(
            (
                json.dumps(
                    {
                        "elapsed_seconds": i * 60,
                        "resources": {"connections": 10, "idle_tx": 0, "lock_waiters": 0},
                        "ledger": {"fixture": i},
                        "calls": {RATIO: 1},
                    }
                )
                + "\n"
            ).encode()
            for i in range(1400)
        ),
    }
    commands = []
    for command in plan.post_run_requirements(run_id)["commands"]:
        commands.append({**command, "exit_code": 0})
        identity = command["id"]
        if identity.startswith("P2-DEFER-02"):
            raw = pool_output(binding, inventory=True)
        elif identity.startswith("P2-DEFER-03"):
            raw = pool_output(binding)
        elif identity.startswith("P2-DEFER-04"):
            index = int(identity[-2:])
            if index <= 4:
                marker = ("FAULT", "RECOVERY", "ROTATION", "BLACKHOLE")[index - 1]
                raw = marked(f"R15_{marker}_WHEEL", binding["locked_wheel_evidence"])
                raw += marked(
                    f"R15_{marker}_RESULT",
                    {
                        "passed": True,
                        "cases": (6, 5, 5, 4)[index - 1],
                        "db_sessions": 0,
                        "permits": 8,
                        "fallback_attempts": 0,
                        "relay_tasks": 0,
                        "production_fence_verified": False,
                        "diagnostic_completed": True,
                        "autonomous_deadline_passed": True,
                        "explicit_rescue_required": False,
                    },
                )
                if index == 4:
                    raw += marked("R15_BLACKHOLE_HOST", {"server_statement_timeout_count": 1})
            elif index in (5, 8):
                raw = marked("R15_SHUTDOWN_WHEEL", binding["locked_wheel_evidence"])
                for mode in ("direct", "pool_fixture"):
                    raw += marked(
                        "R15_LINUX_SSE_DRAIN_ENTRY", {"active_streams": 8, "counts": [17, 8, [17]]}
                    )
                    raw += marked("R15_SHUTDOWN_RESULT", shutdown)
                    raw += marked(
                        "R15_LINUX_SSE_DRAIN",
                        {
                            "mode": mode,
                            "streams_drained": 8,
                            "peer_mode": "idle_open" if index == 8 else "cooperating",
                            "clients_observed_eof": 8 if index == 8 else 0,
                            "concurrent_rest": 8,
                            "returned_permits": 8,
                            "runtime_sessions": 0,
                            "lifespan_closed": True,
                            "formal_acceptance": False,
                        },
                    )
                raw += marked(
                    "R15_SHUTDOWN_HOST", {"fixture_removed": True, "formal_acceptance": False}
                )
            else:
                if index == 6:
                    raw = marked(
                        "R15_SUSTAINED_PAIR",
                        {"cycles": 8, "samples": [{"cycle": i} for i in range(1, 9)]},
                    )
                else:
                    raw = marked(
                        "R15_SUSTAINED_SEED", {"rows": 1260, "pre_acquisition_pit_rows": 0}
                    )
                    raw += marked(
                        "R15_SUSTAINED_RESULT",
                        {
                            "target_seconds": 60,
                            "rest_readers": 8,
                            "streams": 8,
                            "returned_permits": 8,
                            "independent_writers": 3,
                            "ninth_status": 503,
                            "final_runtime_connections": 0,
                        },
                    )
                raw += marked("R15_SHUTDOWN_RESULT", shutdown)
                raw += b"1 passed, 2 warnings in 102.72s (0:01:42)\n"
        else:
            raw = json.dumps(status).encode() + b"\n"
        artifacts[command["stdout"]] = raw
        artifacts[command["stderr"]] = b""
    for name, raw in artifacts.items():
        (post / name).write_bytes(raw)
    manifest = {
        "binding": copy.deepcopy(binding),
        "run_id": run_id,
        "preflight_manifest_sha256": plan.sha(preflight_raw),
        "commands": commands,
        "files": {name: plan.sha(raw) for name, raw in artifacts.items()},
    }
    save_manifest(post, manifest)
    return preflight, post, manifest


def save_manifest(directory, manifest):
    (directory / "manifest.json").write_bytes(json.dumps(manifest).encode())


def replace_artifact(post, manifest, name, raw, *, rehash=True):
    (post / name).write_bytes(raw)
    if rehash:
        manifest["files"][name] = plan.sha(raw)
        save_manifest(post, manifest)


def test_complete_post_run_is_review_only(tmp_path):
    binding = fake_binding()
    preflight, post, _ = post_run_bundle(tmp_path, binding)
    result = plan.assess(binding, preflight, post, run_id="qualified-001")
    assert result["status"] == "EVIDENCE_PRESENT_REVIEW_REQUIRED", result["issues"]
    assert result["post_run_evidence_review_required"] is True
    assert_no_acceptance(result)


@pytest.mark.parametrize(
    ("mutation", "issue"),
    [
        ("wrong_run", "post_run_binding_mismatch"),
        ("wrong_commit", "post_run_binding_mismatch"),
        ("preflight_digest", "post_run_binding_mismatch"),
        ("preflight_without_run", "preflight_run_id_mismatch"),
        ("missing_file", "post_run_file_set_mismatch"),
        ("missing_command", "post_run_command_set_mismatch"),
        ("wrong_command", "post_run_command_set_mismatch"),
        ("swapped_commands", "post_run_command_set_mismatch"),
        ("boolean_exit", "post_run_command_set_mismatch"),
        ("nonzero_exit", "P2-DEFER-02-01:nonzero_exit"),
        ("tampered_stderr", "P2-DEFER-02-01:artifact_invalid_or_missing"),
        ("missing_stdout", "P2-DEFER-02-01:artifact_invalid_or_missing"),
        ("wrong_wheel", "P2-DEFER-02-01:result_not_reviewable"),
        ("failed_clock", "P2-DEFER-03-01:result_not_reviewable"),
        ("failed_abba", "P2-DEFER-03-01:result_not_reviewable"),
        ("skipped_pytest", "P2-DEFER-04-06:result_not_reviewable"),
        ("substituted_pytest", "P2-DEFER-04-06:artifact_invalid_or_missing"),
        ("cancelled_shutdown", "P2-DEFER-04-05:result_not_reviewable"),
        ("wrong_peer", "P2-DEFER-04-08:result_not_reviewable"),
        ("missing_active_stream", "P2-DEFER-04-08:result_not_reviewable"),
        ("stopped_soak", "P2-DEFER-05-01:result_not_reviewable"),
        ("short_soak", "P2-DEFER-05-01:result_not_reviewable"),
        ("wrong_soak_commit", "P2-DEFER-05-01:result_not_reviewable"),
        ("missing_soak_samples", "P2-DEFER-05-01:result_not_reviewable"),
        ("missing_visibility", "P2-DEFER-05-01:result_not_reviewable"),
    ],
)
def test_post_run_rejects_incomplete_or_negative_evidence(tmp_path, mutation, issue):
    binding = fake_binding()
    preflight, post, manifest = post_run_bundle(tmp_path, binding)
    if mutation == "wrong_run":
        manifest["run_id"] = "other-run"
    elif mutation == "wrong_commit":
        manifest["binding"]["commit"] = "d" * 40
    elif mutation == "preflight_digest":
        manifest["preflight_manifest_sha256"] = "a" * 64
    elif mutation == "preflight_without_run":
        raw = json.loads((preflight / "manifest.json").read_bytes())
        del raw["run_id"]
        save_manifest(preflight, raw)
    elif mutation == "missing_file":
        del manifest["files"][plan.SOAK_STATUS]
    elif mutation == "missing_command":
        manifest["commands"].pop()
    elif mutation == "wrong_command":
        manifest["commands"][0]["argv"][-1] = "--balanced"
    elif mutation == "swapped_commands":
        manifest["commands"][:2] = reversed(manifest["commands"][:2])
    elif mutation == "boolean_exit":
        manifest["commands"][0]["exit_code"] = False
    elif mutation == "nonzero_exit":
        manifest["commands"][0]["exit_code"] = 1
    elif mutation == "tampered_stderr":
        replace_artifact(post, manifest, "P2-DEFER-02-01.stderr.txt", b"changed", rehash=False)
    elif mutation == "missing_stdout":
        (post / "P2-DEFER-02-01.stdout.txt").unlink()
    elif mutation == "substituted_pytest":
        replace_artifact(
            post,
            manifest,
            "P2-DEFER-04-06.stdout.txt",
            (post / "P2-DEFER-04-07.stdout.txt").read_bytes(),
        )
    elif mutation in (
        "wrong_wheel",
        "failed_clock",
        "failed_abba",
        "skipped_pytest",
        "cancelled_shutdown",
        "wrong_peer",
        "missing_active_stream",
    ):
        gate, old, new = {
            "wrong_wheel": ("02-01", b'"version": "3.3.4"', b'"version": "3.3.5"'),
            "failed_clock": ("03-01", b'"status": "relative_clock_passed"', b'"status": "failed"'),
            "failed_abba": ("03-01", b'"p95_ms": 100', b'"p95_ms": 156'),
            "skipped_pytest": ("04-06", b"1 passed", b"1 skipped"),
            "cancelled_shutdown": (
                "04-05",
                b'"wait_status": "completed"',
                b'"wait_status": "cancelled"',
            ),
            "wrong_peer": ("04-08", b'"peer_mode": "idle_open"', b'"peer_mode": "cooperating"'),
            "missing_active_stream": ("04-08", b'"active_streams": 8', b'"active_streams": 7'),
        }[mutation]
        name = f"P2-DEFER-{gate}.stdout.txt"
        raw = (post / name).read_bytes()
        # Mutate a single pooled arm in ABBA, preserving the original claimed comparison.
        if mutation == "failed_abba":
            start = raw.index(b'"arm": "pooled"')
            raw = raw[:start] + raw[start:].replace(old, new, 1)
        else:
            assert old in raw
            raw = raw.replace(old, new, 1)
        replace_artifact(post, manifest, name, raw)
    elif mutation == "missing_soak_samples":
        raw = (post / plan.SOAK_SAMPLES).read_bytes().splitlines()
        replace_artifact(post, manifest, plan.SOAK_SAMPLES, b"\n".join(raw[:-1]))
    else:
        status = json.loads((post / plan.SOAK_STATUS).read_bytes())
        key, value = {
            "stopped_soak": ("status", "stopped"),
            "short_soak": ("acceptance_monotonic_seconds", 86399),
            "wrong_soak_commit": ("code_commit", "d" * 40),
            "missing_visibility": ("pit_visibility_waits", 1),
        }[mutation]
        status[key] = value
        replace_artifact(post, manifest, plan.SOAK_STATUS, json.dumps(status).encode())
        replace_artifact(
            post, manifest, "P2-DEFER-05-01.stdout.txt", json.dumps(status).encode() + b"\n"
        )
    save_manifest(post, manifest)
    result = plan.assess(binding, preflight, post, run_id="qualified-001")
    assert result["status"] == "BLOCKED", result["issues"]
    assert issue in result["issues"]
    assert not result["post_run_evidence_review_required"]
    assert_no_acceptance(result)
