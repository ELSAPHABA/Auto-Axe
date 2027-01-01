"""S71: strict aggregate verifier and immutable local operator-selected replay registry."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from test_phase4_replay_jobs import CUTS, ROWS, digest, original_prefix, pack
from test_phase4_replay_jobs import pg17 as _shared_pg17
from test_phase4_replay_report import _child, _complete, _expected
from test_phase4_workflow_replay_checkpoint import SCOPE, _sequence_graph

from autoaxe.domain.synthetic_replay_report import validate_synthetic_replay_report
from autoaxe.infrastructure import synthetic_replay_report_registry as registry

pg17 = _shared_pg17
OWNER = "fixture/Owner:Replay"
OTHER = "fixture/owner:Replay"
RID = "replay_01"
MODULE = "autoaxe.entrypoints.synthetic_replay_report_registry_cli"
INVALID = (ValueError, OSError)
TRUTH = ("TRUE", "FALSE", "UNKNOWN", "SKIPPED", "UNEVALUATED")


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def envelope(data):
    pin = digest(canonical(data))
    return canonical({"report": data, "report_sha256": pin}), pin


def fixture_report():
    # Independent actual original S16 evaluator and S17 checkpoint oracle from
    # S69's tests, not the new verifier or registry.
    body = _expected(_sequence_graph(), ROWS, CUTS, SCOPE, pack(), original_prefix(len(CUTS)))
    decoded = json.loads(body)
    return body, decoded["report_sha256"], decoded["report"]


def publish(root, body, pin, owner=OWNER, rid=RID, approve=True):
    return registry.approve_synthetic_replay_report(
        body=body,
        registry_root=root,
        owner_subject_ref=owner,
        report_id=rid,
        report_sha256=pin,
        approved=approve,
    )


def read(root, pin, approval, owner=OWNER, rid=RID):
    return registry.read_approved_synthetic_replay_report(
        registry_root=root,
        owner_subject_ref=owner,
        report_id=rid,
        report_sha256=pin,
        approval_sha256=approval,
    )


def paths(root, body, pin, owner=OWNER, rid=RID):
    owner_hash, body_hash = digest(owner.encode("ascii")), digest(body)
    receipt = canonical(
        {
            "schema": "synthetic-replay-report-approval-v1",
            "scope": "synthetic-development",
            "owner_sha256": owner_hash,
            "report_id": rid,
            "report_sha256": pin,
            "envelope_sha256": body_hash,
            "report_bytes": len(body),
        }
    )
    return (
        root / f"synthetic-replay-aggregate-{body_hash}.json",
        root / f"synthetic-replay-approved-{owner_hash}-{rid}.json",
        receipt,
        digest(receipt),
    )


def alternate(data):
    # Two valid, distinct envelopes. Counts and both partitions are preserved;
    # the report is a different artifact under a newly chosen external pin,
    # not an amendment of any previous approval.
    return envelope(data | {"request_sha256": "1" * 64})


def test_independent_actual_s16_report_accepts_exact_canonical_envelope_and_external_pin():
    body, pin, expected = fixture_report()
    assert validate_synthetic_replay_report(body, pin) == expected
    assert expected["effective_truth_counts"] == dict(zip(TRUTH, [2, 2, 2, 0, 0], strict=True))
    changed, changed_pin = alternate(expected)
    assert changed != body and changed_pin != pin
    assert validate_synthetic_replay_report(changed, changed_pin) != expected
    with pytest.raises(ValueError):
        validate_synthetic_replay_report(changed, pin)


@pytest.mark.parametrize("cut_count,terminals", [(1, 1), (256, 1), (1, 99), (256, 99)])
def test_count_bounds_and_independent_source_coverage_partitions(cut_count, terminals):
    _, _, base = fixture_report()
    total = cut_count * terminals
    counts = dict.fromkeys(TRUTH, 0)
    counts["UNEVALUATED"] = total
    expected = base | {
        "cut_count": cut_count,
        "condition_result_count": terminals,
        "offered_cut_count": cut_count,
        "missing_offer_cut_count": 0,
        "source_quality_ok_cut_count": 0,
        "source_quality_not_ok_cut_count": cut_count,
        "effective_truth_counts": counts,
        "definite_support_count": 0,
    }
    # Quality can be invalid despite an offered observation. Shapes do not attest
    # actual historical provenance.
    body, pin = envelope(expected)
    assert validate_synthetic_replay_report(body, pin) == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("format_version", "synthetic-replay-report-v0"),
        ("scope", "LIVE"),
        ("external_order_allowed", True),
        ("external_order_allowed", 0),
        ("external_order_allowed", "false"),
        ("request_sha256", "0" * 63),
        ("request_sha256", "A" * 64),
        ("checkpoint_sha256", None),
        ("checkpoint_sha256", "g" * 64),
        ("cut_count", 0),
        ("cut_count", 257),
        ("cut_count", True),
        ("cut_count", 6.0),
        ("cut_count", "6"),
        ("condition_result_count", 0),
        ("condition_result_count", 100),
        ("condition_result_count", True),
        ("offered_cut_count", -1),
        ("offered_cut_count", 6),
        ("missing_offer_cut_count", 0),
        ("missing_offer_cut_count", False),
        ("source_quality_ok_cut_count", 0),
        ("source_quality_not_ok_cut_count", 7),
        ("definite_support_count", 3),
        ("definite_support_count", True),
    ],
)
def test_rehashing_invalid_report_field_does_not_admit_it(field, value):
    _, _, base = fixture_report()
    body, new_pin = envelope(base | {field: value})
    with pytest.raises(ValueError):
        validate_synthetic_replay_report(body, new_pin)


@pytest.mark.parametrize(
    "variant",
    [
        "extra",
        "missing",
        "count-negative",
        "bool",
        "float",
        "count-over",
        "sum-wrong",
        "truth-missing",
        "truth-extra",
        "truth-lowercase",
        "truth-list",
        "support-and-total-disagree",
        "oversized-int",
    ],
)
def test_repinned_structural_and_truth_partition_errors_are_not_valid(variant):
    _, _, raw = fixture_report()
    counts = raw["effective_truth_counts"]
    if variant == "extra":
        raw["private_raw_tape"] = []
    elif variant == "missing":
        del raw["source_quality_ok_cut_count"]
    elif variant == "count-negative":
        counts["TRUE"] = -1
    elif variant == "bool":
        counts["TRUE"] = True
    elif variant == "float":
        counts["TRUE"] = 2.0
    elif variant == "count-over":
        counts["TRUE"] = 7
    elif variant == "sum-wrong":
        counts["UNKNOWN"] = 3
    elif variant == "truth-missing":
        del counts["SKIPPED"]
    elif variant == "truth-extra":
        counts["LIVE"] = 0
    elif variant == "truth-lowercase":
        counts["unknown"] = counts.pop("UNKNOWN")
    elif variant == "truth-list":
        raw["effective_truth_counts"] = list(counts.values())
    elif variant == "support-and-total-disagree":
        counts["UNKNOWN"] -= 1
        counts["TRUE"] += 1
    else:
        counts["TRUE"] = 10**100
    body, pin = envelope(raw)
    with pytest.raises(ValueError):
        validate_synthetic_replay_report(body, pin)


@pytest.mark.parametrize(
    "mutation",
    [
        "newline",
        "space",
        "noncanonical",
        "duplicate-envelope",
        "duplicate-report-key",
        "duplicate-truth-key",
        "bad-utf8",
        "wrong-envelope-hash",
        "extra-envelope-field",
        "nan",
        "unicode-bom",
        "too-big",
        "recursion",
        "native-bytes-type",
    ],
)
def test_wire_format_and_bounded_exact_pin_are_strict(mutation):
    body, pin, raw = fixture_report()
    if mutation == "newline":
        body += b"\n"
    elif mutation == "space":
        body += b" "
    elif mutation == "noncanonical":
        body = json.dumps(json.loads(body)).encode()
    elif mutation == "duplicate-envelope":
        body = b'{"report_sha256":"' + pin.encode() + b'",' + body[1:]
    elif mutation == "duplicate-report-key":
        body = body.replace(b'"cut_count":6', b'"cut_count":6,"cut_count":6')
    elif mutation == "duplicate-truth-key":
        body = body.replace(b'"TRUE":2', b'"TRUE":2,"TRUE":2')
    elif mutation == "bad-utf8":
        body = b"\xff"
    elif mutation == "wrong-envelope-hash":
        body = canonical({"report": raw, "report_sha256": "f" * 64})
    elif mutation == "extra-envelope-field":
        body = canonical(json.loads(body) | {"owner": OWNER})
    elif mutation == "nan":
        body = body.replace(b'"cut_count":6', b'"cut_count":NaN')
    elif mutation == "unicode-bom":
        body = b"\xef\xbb\xbf" + body
    elif mutation == "too-big":
        body = b" " * 4097
    elif mutation == "recursion":
        body = b"[" * 1500 + b"]" * 1500
    else:
        body = bytearray(body)
    with pytest.raises(ValueError):
        validate_synthetic_replay_report(body, pin)


@pytest.mark.parametrize("bad_pin", [None, False, "", "a" * 63, "G" * 64, "0" * 64])
def test_correct_body_requires_independent_exact_report_pin(bad_pin):
    body, _, _ = fixture_report()
    with pytest.raises(ValueError):
        validate_synthetic_replay_report(body, bad_pin)


def _cli(cwd, *args):
    keep = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "LANG",
        "LC_ALL",
        "USERPROFILE",
        "LOCALAPPDATA",
        "HOME",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(
        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    return subprocess.run(
        [sys.executable, "-B", "-P", "-m", MODULE, *map(str, args)],
        cwd=cwd,
        env=env,
        capture_output=True,
        timeout=45,
        check=False,
    )


def _import_args(root, source, pin):
    return [
        "import",
        "--source-file",
        source,
        "--registry-root",
        root,
        "--owner-subject-ref",
        OWNER,
        "--report-id",
        RID,
        "--report-sha256",
        pin,
        "--approve",
    ]


def _read_args(root, pin, approval):
    return [
        "read",
        "--registry-root",
        root,
        "--owner-subject-ref",
        OWNER,
        "--report-id",
        RID,
        "--report-sha256",
        pin,
        "--approval-sha256",
        approval,
    ]


def _reject(proc, *secrets):
    assert proc.returncode == 2 and proc.stdout == b""
    assert proc.stderr.strip()
    for private in (*secrets, OWNER, OTHER, "PRIVATE_BAD"):
        assert str(private).encode() not in proc.stderr


def files(root):
    return {p.name: p.read_bytes() for p in root.iterdir()}


def test_explicit_approval_publishes_only_exact_content_and_owner_id_marker(tmp_path):
    root = tmp_path / "registry"
    root.mkdir()
    body, pin, _ = fixture_report()
    asset, marker, expected, approval = paths(root, body, pin)
    for no in (False, 1, "true", None):
        with pytest.raises(ValueError):
            publish(root, body, pin, approve=no)
        assert not list(root.iterdir())
    assert publish(root, body, pin) == approval
    assert asset.read_bytes() == body and marker.read_bytes() == expected
    assert files(root) == {asset.name: body, marker.name: expected}
    before = (asset.stat().st_mtime_ns, marker.stat().st_mtime_ns)
    assert publish(root, body, pin) == approval
    assert read(root, pin, approval) == body
    assert (asset.stat().st_mtime_ns, marker.stat().st_mtime_ns) == before


def test_same_body_two_owner_bindings_case_sensitive_even_on_ntfs(tmp_path):
    body, pin, _ = fixture_report()
    a = publish(tmp_path, body, pin)
    b = publish(tmp_path, body, pin, owner=OTHER)
    assert a != b
    assert len(files(tmp_path)) == 3  # one asset; separate hashed marker for each exact owner
    assert read(tmp_path, pin, a) == read(tmp_path, pin, b, owner=OTHER) == body
    with pytest.raises(INVALID):
        read(tmp_path, pin, a, owner=OTHER)
    with pytest.raises(INVALID):
        read(tmp_path, pin, b)
    with pytest.raises(INVALID):
        read(tmp_path, pin, a, rid="missing")


def test_conflicting_binding_and_external_pin_do_not_replace_existing_commitment(tmp_path):
    body, pin, data = fixture_report()
    first = publish(tmp_path, body, pin)
    changed, other_pin = alternate(data)
    before = files(tmp_path)
    with pytest.raises(INVALID):
        publish(tmp_path, changed, other_pin)
    with pytest.raises(INVALID):
        publish(tmp_path, changed, pin)
    with pytest.raises(INVALID):
        read(tmp_path, other_pin, first)
    with pytest.raises(INVALID):
        read(tmp_path, pin, "0" * 64)
    assert files(tmp_path) == before
    assert read(tmp_path, pin, first) == body


@pytest.mark.parametrize(
    ("owner", "rid"),
    [
        ("", RID),
        ("with spaces", RID),
        ("a" * 256, RID),
        ("한글", RID),
        (None, RID),
        (OWNER, ""),
        (OWNER, ".."),
        (OWNER, "../other"),
        (OWNER, "A"),
        (OWNER, "a" * 65),
        (OWNER, "a/b"),
        (OWNER, "a\\b"),
        (OWNER, ".a"),
        (OWNER, "a:b"),
    ],
)
def test_untrusted_owner_or_report_id_no_path_escape(tmp_path, owner, rid):
    body, pin, _ = fixture_report()
    root = tmp_path / "registry"
    root.mkdir()
    with pytest.raises(INVALID):
        publish(root, body, pin, owner=owner, rid=rid)
    assert not list(root.iterdir())
    assert list(tmp_path.iterdir()) == [root]


@pytest.mark.parametrize(
    "conflict", ["asset-dir", "marker-dir", "asset-different", "marker-different"]
)
def test_nonordinary_or_different_uncommitted_path_not_overwritten(tmp_path, conflict):
    body, pin, _ = fixture_report()
    asset, marker, receipt, _ = paths(tmp_path, body, pin)
    path = asset if conflict.startswith("asset") else marker
    if conflict.endswith("dir"):
        path.mkdir()
    else:
        path.write_bytes(b"private-existing")
    with pytest.raises(INVALID):
        publish(tmp_path, body, pin)
    if conflict.endswith("dir"):
        assert path.is_dir() and not list(path.iterdir())
    else:
        assert path.read_bytes() == b"private-existing"
    assert not marker.is_file() or marker.read_bytes() != receipt


@pytest.mark.parametrize(
    "damage", ["missing-asset", "corrupt-asset", "corrupt-marker", "wrong-owner-marker"]
)
def test_committed_binding_damage_is_rejected_without_silent_repair(tmp_path, damage):
    body, pin, _ = fixture_report()
    approval = publish(tmp_path, body, pin)
    asset, marker, receipt, _ = paths(tmp_path, body, pin)
    if damage == "missing-asset":
        asset.unlink()
    elif damage == "corrupt-asset":
        asset.write_bytes(body + b"\n")
    elif damage == "corrupt-marker":
        marker.write_bytes(receipt + b"\n")
    else:
        changed = json.loads(receipt)
        changed["owner_sha256"] = digest(OTHER.encode())
        marker.write_bytes(canonical(changed))
    before = files(tmp_path)
    with pytest.raises(INVALID):
        read(tmp_path, pin, approval)
    with pytest.raises(INVALID):
        publish(tmp_path, body, pin)
    assert files(tmp_path) == before


@pytest.mark.parametrize(
    "mode", ["counter", "scope", "owner", "identity", "size", "duplicate", "wrong-pin"]
)
def test_rehashed_forged_receipt_or_invalid_payload_does_not_bypass_verification(tmp_path, mode):
    body, pin, data = fixture_report()
    asset, marker, receipt, _ = paths(tmp_path, body, pin)
    if mode in ("counter", "scope"):
        if mode == "counter":
            data["effective_truth_counts"]["TRUE"] += 1
        else:
            data["external_order_allowed"] = True
        bad_body, bad_pin = envelope(data)
        # A completely fresh syntactically well-formed marker binding the
        # invalid body cannot launder its semantic report via checksums.
        asset, marker, receipt, _ = paths(tmp_path, bad_body, bad_pin)
        asset.write_bytes(bad_body)
        marker.write_bytes(receipt)
        with pytest.raises(INVALID):
            read(tmp_path, bad_pin, digest(receipt))
        return
    altered = json.loads(receipt)
    if mode == "owner":
        altered["owner_sha256"] = digest(OTHER.encode())
    elif mode == "identity":
        altered["report_id"] = "different"
    elif mode == "size":
        altered["report_bytes"] = True
    elif mode == "wrong-pin":
        altered["report_sha256"] = "e" * 64
    marker_body = canonical(altered)
    if mode == "duplicate":
        marker_body = b'{"report_id":"' + RID.encode() + b'",' + marker_body[1:]
    asset.write_bytes(body)
    marker.write_bytes(marker_body)
    before = files(tmp_path)
    with pytest.raises(INVALID):
        read(tmp_path, pin, digest(marker_body))
    assert files(tmp_path) == before


@pytest.mark.parametrize("equal", [True, False])
def test_two_real_publishers_cannot_replace_binding_under_race(tmp_path, equal):
    first, first_pin, data = fixture_report()
    second, second_pin = (first, first_pin) if equal else alternate(data)
    gate = Barrier(2)

    def contender(body, pin):
        gate.wait(timeout=10)
        try:
            return publish(tmp_path, body, pin)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [
            pool.submit(contender, first, first_pin),
            pool.submit(contender, second, second_pin),
        ]
        got = [task.result(timeout=20) for task in results]
    if equal:
        assert got[0] == got[1] == paths(tmp_path, first, first_pin)[-1]
        assert len(files(tmp_path)) == 2
    else:
        assert got.count(None) == 1
        winner = 0 if got[0] else 1
        chosen, pin = (first, first_pin) if winner == 0 else (second, second_pin)
        assert read(tmp_path, pin, got[winner]) == chosen
        marker = paths(tmp_path, chosen, pin)[1].name
        assert len([x for x in tmp_path.iterdir() if "approved" in x.name]) == 1
        assert marker in files(tmp_path)
    assert all(p.name.startswith("synthetic-replay-") for p in tmp_path.iterdir())


def test_marker_failure_before_publication_allows_explicit_identical_retry(tmp_path, monkeypatch):
    body, pin, _ = fixture_report()
    asset, marker, receipt, approval = paths(tmp_path, body, pin)
    original = os.link

    def link(src, dst, *args, **kwargs):
        if Path(dst) == marker:
            raise OSError("simulated failure before committing marker")
        return original(src, dst, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(os, "link", link)
        with pytest.raises(OSError):
            publish(tmp_path, body, pin)
    assert not marker.exists()
    assert asset.read_bytes() == body
    assert files(tmp_path) == {asset.name: body}
    with pytest.raises(INVALID):
        read(tmp_path, pin, approval)
    assert publish(tmp_path, body, pin) == approval
    assert marker.read_bytes() == receipt
    assert read(tmp_path, pin, approval) == body


def test_cold_cli_accepts_one_lf_transport_and_read_after_original_removed(tmp_path):
    body, pin, _ = fixture_report()
    root = tmp_path / "registry"
    root.mkdir()
    source = tmp_path / "source.json"
    source.write_bytes(body + b"\n")
    verified = _cli(tmp_path, "verify", "--source-file", source, "--report-sha256", pin)
    assert verified.returncode == 0 and verified.stdout == body + b"\n" and not verified.stderr
    imported = _cli(tmp_path, *_import_args(root, source, pin))
    expected = paths(root, body, pin)[-1]
    assert imported.returncode == 0 and imported.stdout == expected.encode() + b"\n"
    assert not imported.stderr
    source.unlink()
    first = files(root)
    status = _cli(tmp_path, *_read_args(root, pin, expected))
    assert status.returncode == 0 and status.stdout == body + b"\n" and not status.stderr
    assert files(root) == first


@pytest.mark.parametrize(
    "bad", ["double-lf", "crlf", "spaces", "empty", "directory", "hardlink", "large"]
)
def test_cli_source_requires_bounded_single_link_ordinary_canonical_input(tmp_path, bad):
    body, pin, _ = fixture_report()
    source = tmp_path / "source.json"
    if bad == "directory":
        source.mkdir()
    elif bad == "hardlink":
        original = tmp_path / "original.json"
        original.write_bytes(body)
        os.link(original, source)
    else:
        variants = {
            "double-lf": body + b"\n\n",
            "crlf": body + b"\r\n",
            "spaces": body + b" ",
            "empty": b"",
            "large": b"x" * 4098,
        }
        source.write_bytes(variants[bad])
    root = tmp_path / "registry"
    root.mkdir()
    proc = _cli(tmp_path, *_import_args(root, source, pin))
    _reject(proc, source, root, pin)
    assert not list(root.iterdir())


@pytest.mark.parametrize(
    "kind",
    [
        "missing-approve",
        "double-approve",
        "wrong-pin",
        "owner-duplicate",
        "pin-duplicate",
        "unknown-arg",
        "abbrev",
        "source-in-root",
        "missing-root",
    ],
)
def test_cli_import_is_explicit_and_does_not_create_unrequested_bindings(tmp_path, kind):
    body, pin, _ = fixture_report()
    root = tmp_path / "registry"
    if kind != "missing-root":
        root.mkdir()
    source = (root if kind == "source-in-root" else tmp_path) / "source.json"
    source.write_bytes(body)
    args = _import_args(root, source, pin)
    if kind == "missing-approve":
        args.pop()
    elif kind == "double-approve":
        args.append("--approve")
    elif kind == "wrong-pin":
        args[-2] = "f" * 64
    elif kind == "owner-duplicate":
        args.extend(["--owner-subject-ref", "PRIVATE_BAD"])
    elif kind == "pin-duplicate":
        args.extend(["--report-sha256", pin])
    elif kind == "unknown-arg":
        args.extend(["--other", "PRIVATE_BAD"])
    elif kind == "abbrev":
        args[args.index("--source-file")] = "--source"
    before = list(root.iterdir()) if root.exists() else None
    proc = _cli(tmp_path, *args)
    _reject(proc, source, root, pin)
    assert (list(root.iterdir()) if root.exists() else None) == before


@pytest.mark.integration
def test_actual_pg17_s69_cli_generated_aggregate_import_and_offline_cold_read(pg17, tmp_path):
    # The producer is the real S69 CLI reading a completed S67 job, on an
    # isolated temporary database. S71 cold reader is not passed a DSN at all.
    job = _complete(pg17, pack())
    produced = _child(pg17, job)
    assert produced.returncode == 0 and not produced.stderr
    body, pin, data = fixture_report()
    assert produced.stdout.encode() == body + b"\n"
    assert job.checkpoint_sha256 == data["checkpoint_sha256"]
    assert validate_synthetic_replay_report(body, pin) == data
    root = tmp_path / "registry"
    root.mkdir()
    source = tmp_path / "real-export.json"
    source.write_bytes(produced.stdout.encode())
    approval = paths(root, body, pin)[-1]
    imported = _cli(tmp_path, *_import_args(root, source, pin))
    assert imported.returncode == 0 and imported.stdout == approval.encode() + b"\n"
    source.unlink()
    reread = _cli(tmp_path, *_read_args(root, pin, approval))
    assert reread.returncode == 0 and reread.stdout == body + b"\n"
    assert not reread.stderr


def test_quality_ok_cannot_exceed_offered_observations_even_with_consistent_partitions():
    _, _, data = fixture_report()
    data.update(
        offered_cut_count=0,
        missing_offer_cut_count=6,
        source_quality_ok_cut_count=1,
        source_quality_not_ok_cut_count=5,
    )
    body, pin = envelope(data)
    with pytest.raises(ValueError):
        validate_synthetic_replay_report(body, pin)
