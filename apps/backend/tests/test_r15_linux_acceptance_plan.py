"""No timed workload, Docker, network or real qualification evidence."""

import copy
import json
import subprocess
import sys

import pytest
import r15_linux_acceptance_plan as plan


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
    assert commands[-3]["env"] == {"AUTOAXE_R15_LINUX_SSE_SHUTDOWN": "1"}
    for command, opt_in in zip(
        commands[-2:], ("AUTOAXE_R15_SUSTAINED_RECOVERY", "AUTOAXE_R15_SUSTAINED"), strict=True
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
