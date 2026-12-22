"""Immutable local registry proofs using real S62 synthetic evidence, not a web authorizer."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from threading import Barrier

import pytest
from test_phase4_friday_research_report import (
    CUT,
    OUTCOMES,
    PINS,
    SRC,
    WA,
    WB,
    A,
    B,
    _bundle,
    _issue,
    _pin,
    _read,
    _tape,
)

from autoaxe.infrastructure.friday_research_registry import (
    approve_friday_research_report,
    read_approved_friday_research_report,
)

OWNER = "synthetic/Owner:A"
OTHER = "synthetic/owner:A"  # The raw subject is never a path, even on case-insensitive hosts.
RID = "weekly_2026-01"
MODULE = "autoaxe.entrypoints.friday_research_registry_cli"
INVALID = (OSError, ValueError)


def digest(data):
    return sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def receipt(root, manifest, body, owner=OWNER, rid=RID):
    who, what = digest(owner.encode("ascii")), digest(body)
    meta = dict(
        schema="friday-report-approval-v1",
        scope="synthetic-development",
        owner_sha256=who,
        report_id=rid,
        manifest_sha256=manifest,
        report_sha256=what,
        report_bytes=len(body),
    )
    marker = canonical(meta)
    return (
        root / f"friday-aggregate-{what}.json",
        root / f"friday-approved-{who}-{rid}.json",
        marker,
        digest(marker),
    )


def publish(src, root, pin, owner=OWNER, rid=RID, approved=True):
    return approve_friday_research_report(
        source_root=src,
        registry_root=root,
        owner_subject_ref=owner,
        report_id=rid,
        manifest_sha256=pin,
        approved=approved,
    )


def read(root, pin, owner=OWNER, rid=RID):
    return read_approved_friday_research_report(
        registry_root=root, owner_subject_ref=owner, report_id=rid, approval_sha256=pin
    )


def cli(cwd, *args):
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
    env.update(PYTHONPATH=str(SRC), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-B", "-P", "-m", MODULE, *map(str, args)],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
        timeout=60,
    )


@pytest.fixture(scope="module")
def issues():
    return _pin(_issue(A, WA)), _pin(_issue(B, WB))


@pytest.fixture
def files(tmp_path, issues):
    source = tmp_path / "operator-private-source"
    root = tmp_path / "registry"
    root.mkdir()
    pin, _ = _bundle(source, issues)
    return source, root, pin, _read(source, pin)


def test_exact_immutable_approval_persists_only_verified_aggregate_and_provenance(files):
    src, root, pin, body = files
    obj, marker, meta, external = receipt(root, pin, body)
    original = {f.name: f.read_bytes() for f in src.iterdir()}
    sentinel = root / "another-task.tmp"
    sentinel.write_bytes(b"do not touch")
    assert publish(src, root, pin) == external
    assert read(root, external) == obj.read_bytes() == body
    assert marker.read_bytes() == meta
    assert {p.name for p in root.iterdir()} == {obj.name, marker.name, sentinel.name}
    raw = json.loads(body)
    assert raw["pooled"]["counts"]["scored_count"] == 4
    assert (raw["pooled"]["baseline"]["brier_exact"], raw["pooled"]["knn"]["brier_exact"]) == (
        "11/48",
        "5/18",
    )
    assert raw["mode"] == "RESEARCH_EOD" and raw["external_order_allowed"] is False
    for private in (OWNER, pin, OUTCOMES[0].ref, str(src), "feature_fixes"):
        assert private.encode() not in body
    assert OWNER.encode() not in meta
    stat = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in (obj, marker)}
    assert publish(src, root, pin) == external
    assert {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in (obj, marker)} == stat
    assert {f.name: f.read_bytes() for f in src.iterdir()} == original
    assert sentinel.read_bytes() == b"do not touch"


def test_separate_import_and_read_processes_return_only_pin_and_report_even_without_source(
    files, tmp_path
):
    src, root, pin, body = files
    _, _, _, external = receipt(root, pin, body)
    result = cli(
        tmp_path,
        "import",
        "--source-root",
        src,
        "--registry-root",
        root,
        "--owner-subject-ref",
        OWNER,
        "--report-id",
        RID,
        "--manifest-sha256",
        pin,
        "--approve",
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, external.encode() + b"\n", b"")
    # Owner-controlled files exclusively created by this test; no originals available to child.
    for leaf in src.iterdir():
        assert leaf.is_file() and leaf.parent == src
        leaf.unlink()
    src.rmdir()
    rerun = cli(
        tmp_path,
        "read",
        "--registry-root",
        root,
        "--owner-subject-ref",
        OWNER,
        "--report-id",
        RID,
        "--approval-sha256",
        external,
    )
    assert (rerun.returncode, rerun.stdout, rerun.stderr) == (0, body + b"\n", b"")
    assert read(root, external) == body


def test_foreign_account_and_separate_identical_aggregate_do_not_alias_bindings(files):
    src, root, pin, body = files
    a, b = (publish(src, root, pin, owner=o) for o in (OWNER, OTHER))
    c = publish(src, root, pin, owner=OWNER, rid="second")
    assert len({a, b, c, pin, digest(body)}) == 5
    assert read(root, a) == read(root, b, owner=OTHER) == read(root, c, rid="second") == body
    for who, rid, wrong in (
        (OTHER, RID, a),
        (OWNER, RID, b),
        (OWNER, "second", a),
        (OWNER, RID, c),
        (OWNER, RID, pin),
        (OWNER, RID, digest(body)),
        ("undeclared", RID, a),
    ):
        with pytest.raises(INVALID):
            read(root, wrong, who, rid)
    assert len(tuple(root.glob("friday-aggregate-*.json"))) == 1
    assert len(tuple(root.glob("friday-approved-*.json"))) == 3


def equal_output_manifest(src, issues):
    late = CUT + timedelta(days=9)
    future = replace(
        OUTCOMES[-1],
        ref="withheld-extra-future",
        event_at=late,
        available_at=late,
        ingested_at=late,
    )
    p, _ = _bundle(src, issues, tape=_tape((*OUTCOMES, future)))
    return p


def test_new_provenance_conflicts_even_if_body_bytes_identical(files, issues):
    src, root, pin, body = files
    old = publish(src, root, pin)
    later = equal_output_manifest(src, issues)
    assert later != pin and _read(src, later) == body
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    with pytest.raises(INVALID):
        publish(src, root, later)
    assert read(root, old) == body
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    distinct = publish(src, root, later, rid="later-approval")
    assert distinct != old and read(root, distinct, rid="later-approval") == body


@pytest.mark.parametrize("value", [False, None, 0, 1, "yes", [], "true"])
def test_only_native_true_approval_proceeds_even_to_filesystem_inspection(
    files, monkeypatch, value
):
    src, root, pin, _ = files

    def untouched(*args, **kwargs):
        pytest.fail("approval rejection must precede filesystem access")

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", untouched)
        m.setattr(Path, "stat", untouched)
        m.setattr(Path, "open", untouched)
        m.setattr(os, "link", untouched)
        with pytest.raises(INVALID):
            publish(src, root, pin, approved=value)
    assert list(root.iterdir()) == []


@pytest.mark.parametrize(
    ("owner", "rid"),
    [
        ("", RID),
        ("x" * 256, RID),
        ("owner name", RID),
        (" leading", RID),
        ("trailing ", RID),
        ("한글", RID),
        ("\x00", RID),
        ("a\nb", RID),
        (False, RID),
        (OWNER, ""),
        (OWNER, "a" * 65),
        (OWNER, "friday-demo-v1"),
        (OWNER, "X"),
        (OWNER, "Uppercase"),
        (OWNER, ".hidden"),
        (OWNER, "_prefix"),
        (OWNER, "-prefix"),
        (OWNER, "../folder"),
        (OWNER, "a/b"),
        (OWNER, "a\\b"),
        (OWNER, "a:b"),
        (OWNER, "x."),
        (OWNER, False),
    ],
)
def test_owner_and_report_id_domains_are_bounded_and_never_used_as_input_paths(files, owner, rid):
    src, root, pin, body = files
    with pytest.raises(INVALID):
        publish(src, root, pin, owner, rid)
    with pytest.raises(INVALID):
        read(root, digest(body), owner, rid)
    assert list(root.iterdir()) == []


@pytest.mark.parametrize(
    ("owner", "rid"), [("!", "0"), ("~" * 255, "x" + "_" * 63), ("private/alpha|B:Z", "0-x_y")]
)
def test_literal_boundary_owner_is_digest_mapped_and_opaque_id_is_preserved(files, owner, rid):
    src, root, pin, body = files
    obj, mark, data, expected = receipt(root, pin, body, owner, rid)
    assert publish(src, root, pin, owner, rid) == expected
    assert (
        mark.read_bytes() == data and obj.read_bytes() == read(root, expected, owner, rid) == body
    )
    assert {p.parent for p in root.iterdir()} == {root}


@pytest.mark.parametrize(
    "which", ["same", "alias", "missing-source", "missing-registry", "file-source", "file-registry"]
)
def test_operator_supplies_existing_distinct_local_directories(files, tmp_path, which):
    src, root, pin, _ = files
    regular = tmp_path / "not-a-directory"
    regular.write_text("fixture")
    a, b = {
        "same": (src, src),
        "alias": (src, src / ".." / src.name),
        "missing-source": (tmp_path / "absent", root),
        "missing-registry": (src, tmp_path / "absent"),
        "file-source": (regular, root),
        "file-registry": (src, regular),
    }[which]
    source_contents = {p.name: p.read_bytes() for p in src.iterdir()}
    with pytest.raises(INVALID):
        publish(a, b, pin)
    assert not (tmp_path / "absent").exists() and list(root.iterdir()) == []
    assert {p.name: p.read_bytes() for p in src.iterdir()} == source_contents


@pytest.mark.parametrize("part", ["manifest", "first-issue", "outcomes"])
def test_changed_source_files_deny_publication_without_touching_unrelated_files(files, part):
    src, root, pin, body = files
    mf = json.loads((src / f"{PINS[2]}-{pin}.json").read_bytes())
    prefix, target = {
        "manifest": (PINS[2], pin),
        "first-issue": (PINS[0], mf["issue_sha256"][0]),
        "outcomes": (PINS[1], mf["outcomes_sha256"]),
    }[part]
    file = src / f"{prefix}-{target}.json"
    file.write_bytes(file.read_bytes() + b" ")
    sentinel = root / "unrelated.keep"
    sentinel.write_bytes(b"intact")
    with pytest.raises(INVALID):
        publish(src, root, pin)
    with pytest.raises(INVALID):
        read(root, receipt(root, pin, body)[3])
    assert list(root.iterdir()) == [sentinel] and sentinel.read_bytes() == b"intact"


@pytest.mark.parametrize("stage", ["object", "marker", "fsync-object", "fsync-marker"])
def test_failure_before_publication_keeps_old_binding_and_retry_completes(
    files, issues, monkeypatch, stage
):
    src, root, pin, body = files
    prior = publish(src, root, pin, rid="prior")
    other, _ = _bundle(src, issues, cut=WB.fit_at + timedelta(microseconds=1))
    fresh = _read(src, other)
    obj, marker, _, expected = receipt(root, other, fresh)
    original = {p.name: p.read_bytes() for p in root.iterdir()}
    unrelated = root / ".friday-someone-else.tmp"
    unrelated.write_bytes(b"retain")
    assert fresh != body
    linked = []
    synced = []
    seen = []
    real_link, real_sync = os.link, os.fsync

    def observe():
        assert read(root, prior, rid="prior") == body
        with pytest.raises(INVALID):
            read(root, expected)

    def link(src, dst, *args, **kwargs):
        observe()
        dst = Path(dst)
        linked.append(dst.name)
        if (stage == "marker" and dst == marker) or (stage == "object" and dst == obj):
            seen.append(stage)
            raise OSError("injected before link")
        return real_link(src, dst, *args, **kwargs)

    def sync(fd):
        synced.append(fd)
        if len(synced) == {"fsync-object": 1, "fsync-marker": 2}.get(stage, 0):
            observe()
            seen.append(stage)
            raise OSError("injected before fsync")
        return real_sync(fd)

    with monkeypatch.context() as g:
        g.setattr(os, "link", link)
        g.setattr(os, "fsync", sync)
        with pytest.raises(INVALID):
            publish(src, root, other)
    assert (
        seen == [stage]
        and linked
        == {
            "fsync-object": [],
            "object": [obj.name],
            "fsync-marker": [obj.name],
            "marker": [obj.name, marker.name],
        }[stage]
    )
    assert not marker.exists() and read(root, prior, rid="prior") == body
    assert set(p.name for p in root.iterdir()) <= {*original, unrelated.name, obj.name}
    for name, data in original.items():
        assert (root / name).read_bytes() == data
    assert unrelated.read_bytes() == b"retain"
    assert publish(src, root, other) == expected and read(root, expected) == fresh


def test_acknowledgement_lost_after_real_marker_publication_is_not_an_unpublish(files, monkeypatch):
    src, root, pin, body = files
    _, marker, _, expected = receipt(root, pin, body)
    real = os.link

    def link(src, dst, *args, **kw):
        result = real(src, dst, *args, **kw)
        if Path(dst) == marker:
            assert read(root, expected) == body
            raise OSError("reply lost after final marker")
        return result

    with monkeypatch.context() as g:
        g.setattr(os, "link", link)
        with pytest.raises(INVALID):
            publish(src, root, pin)
    assert read(root, expected) == body
    assert publish(src, root, pin) == expected and len(tuple(root.iterdir())) == 2


@pytest.mark.parametrize(
    "different", [False, True], ids=["identical", "conflicting-manifest-with-identical-body"]
)
def test_four_concurrent_writers_never_replace_owner_id_binding(files, issues, different):
    src, root, pin, body = files
    other = equal_output_manifest(src, issues) if different else pin
    assert _read(src, other) == body
    gate = Barrier(4)

    def submit(m):
        gate.wait(timeout=15)
        try:
            return publish(src, root, m)
        except INVALID:
            return None

    args = (pin, other, pin, other)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(submit, args))
    winners = {x for x in results if x is not None}
    assert len(winners) == 1
    approved = winners.pop()
    assert sum(x is not None for x in results) == (2 if different else 4)
    marker_pin = {m: receipt(root, m, body)[3] for m in set(args)}
    for result, submitted in zip(results, args, strict=True):
        assert result == (approved if marker_pin[submitted] == approved else None)
    assert read(root, approved) == body and len(tuple(root.iterdir())) == 2


@pytest.mark.parametrize(
    "defect",
    [
        "body-corrupt",
        "body-truncated",
        "body-absent",
        "marker-corrupt",
        "marker-oversized",
        "body-oversized",
    ],
)
def test_detects_corruption_without_repair_or_leaking_data(files, defect):
    src, root, pin, body = files
    obj, marker, _, approved = receipt(root, pin, body)
    assert publish(src, root, pin) == approved
    if defect == "body-absent":
        obj.unlink()
    else:
        path = marker if defect.startswith("marker") else obj
        data = path.read_bytes()
        new = (
            (data[:-1] + b"!")
            if defect.endswith("corrupt")
            else (
                data[:-12]
                if defect.endswith("truncated")
                else b"X" * ((4096 if path == marker else 1024 * 1024) + 1)
            )
        )
        path.write_bytes(new)
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    with pytest.raises(INVALID):
        read(root, approved)
    with pytest.raises(INVALID):
        publish(src, root, pin)
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before


@pytest.mark.parametrize(
    "which",
    [
        "extra",
        "missing",
        "duplicate",
        "newline",
        "wrong-scope",
        "wrong-schema",
        "foreign-owner",
        "different-id",
        "invalid-manifest-pin",
        "invalid-body-pin",
        "boolean-size",
        "wrong-size",
        "zero-size",
        "oversized-claim",
        "non-utf8",
    ],
)
def test_even_explicitly_repinned_receipt_must_obey_exact_schema_and_requested_identity(
    files, which
):
    src, root, pin, body = files
    obj, marker, raw, original = receipt(root, pin, body)
    assert publish(src, root, pin) == original
    d = json.loads(raw)
    if which == "extra":
        d["file"] = "private-path"
    elif which == "missing":
        del d["scope"]
    elif which == "wrong-scope":
        d["scope"] = "live"
    elif which == "wrong-schema":
        d["schema"] = "friday-report-approval-v2"
    elif which == "foreign-owner":
        d["owner_sha256"] = digest(OTHER.encode("ascii"))
    elif which == "different-id":
        d["report_id"] = "other-approval"
    elif which == "invalid-manifest-pin":
        d["manifest_sha256"] = "not-a-pin"
    elif which == "invalid-body-pin":
        d["report_sha256"] = "UPPER"
    elif which == "boolean-size":
        d["report_bytes"] = True
    elif which == "wrong-size":
        d["report_bytes"] = len(body) + 1
    elif which == "zero-size":
        d["report_bytes"] = 0
    elif which == "oversized-claim":
        d["report_bytes"] = (1 << 20) + 1
    candidate = canonical(d)
    if which == "duplicate":
        candidate = b'{"scope":"synthetic-development",' + raw[1:]
    elif which == "newline":
        candidate += b"\n"
    elif which == "non-utf8":
        candidate = b'{"bad":"\xff"}'
    marker.write_bytes(candidate)
    with pytest.raises(INVALID):
        read(root, digest(candidate))
    assert obj.read_bytes() == body and marker.read_bytes() == candidate


@pytest.mark.parametrize("which", ["registry-root", "aggregate", "receipt"])
def test_rejects_actual_link_or_windows_junction_at_registry_boundary(files, tmp_path, which):
    src, root, pin, body = files
    obj, marker, _, approved = receipt(root, pin, body)
    assert publish(src, root, pin) == approved
    query_root = root
    if which == "registry-root":
        link = tmp_path / "alias-registry"
        target = root
        query_root = link
    else:
        link = {"aggregate": obj, "receipt": marker}[which]
        target = tmp_path / "saved-test-leaf"
        link.rename(target)
    junction = False
    try:
        link.symlink_to(target, target_is_directory=which == "registry-root")
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
            raise
        if which != "registry-root":
            target = tmp_path / "unlinked-other-dir"
            target.mkdir()
        made = subprocess.run(
            [
                os.environ["COMSPEC"],
                "/d",
                "/c",
                "mklink",
                "/J",
                str(link.relative_to(tmp_path)),
                str(target.relative_to(tmp_path)),
            ],
            cwd=tmp_path,
            capture_output=True,
            check=False,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert made.returncode == 0 and link.is_junction() and link.resolve() == target.resolve()
        junction = True
    try:
        with pytest.raises(INVALID):
            read(query_root, approved)
    finally:
        if junction:
            link.rmdir()
        else:
            link.unlink()
        assert target.exists()


@pytest.mark.parametrize(
    "bad",
    [
        "no-approval",
        "foreign",
        "duplicate-owner",
        "duplicate-approval",
        "unknown-flag",
        "wrong-external",
    ],
)
def test_failed_cli_does_not_echo_private_files_arguments_or_unverified_bytes(files, tmp_path, bad):
    src, root, pin, body = files
    approved = publish(src, root, pin)
    lookup = [
        "read",
        "--registry-root",
        root,
        "--owner-subject-ref",
        OWNER,
        "--report-id",
        RID,
        "--approval-sha256",
        approved,
    ]
    imp = [
        "import",
        "--registry-root",
        root,
        "--source-root",
        src,
        "--owner-subject-ref",
        OWNER,
        "--report-id",
        RID,
        "--manifest-sha256",
        pin,
    ]
    if bad == "no-approval":
        args = imp
    elif bad == "duplicate-approval":
        args = [*imp, "--approve", "--approve"]
    elif bad == "duplicate-owner":
        args = [*lookup, "--owner-subject-ref", OTHER]
    elif bad == "unknown-flag":
        args = [*lookup, "--select-file", str(src / "never-open-me")]
    elif bad == "wrong-external":
        args = [*lookup[:-1], digest(body)]
    else:
        args = [
            "read",
            "--registry-root",
            root,
            "--owner-subject-ref",
            OTHER,
            "--report-id",
            RID,
            "--approval-sha256",
            approved,
        ]
    result = cli(tmp_path, *args)
    assert result.returncode == 2 and result.stdout == b"" and result.stderr.strip()
    for private in (
        str(root),
        str(src),
        pin,
        approved,
        OWNER,
        OTHER,
        "never-open-me",
        "Traceback",
        OUTCOMES[0].ref,
    ):
        assert private.encode() not in result.stderr
    assert read(root, approved) == body


@pytest.mark.parametrize(
    "bad_pin", [None, False, b"0" * 64, "A" * 64, "a" * 63, "a" * 65, "../unknown"]
)
def test_strict_external_pins_for_import_and_read_do_not_find_other_files(files, bad_pin):
    src, root, _, _ = files
    with pytest.raises(INVALID):
        publish(src, root, bad_pin)
    with pytest.raises(INVALID):
        read(root, bad_pin)
    assert not list(root.iterdir())


def test_omitting_permission_is_not_approval(files):
    src, root, pin, _ = files
    with pytest.raises(INVALID):
        approve_friday_research_report(
            source_root=src,
            registry_root=root,
            owner_subject_ref=OWNER,
            report_id=RID,
            manifest_sha256=pin,
        )
    assert not list(root.iterdir())


def test_conflicting_actual_outputs_in_flight_bind_exactly_one_and_never_publish_the_loser(
    files, issues, monkeypatch
):
    src, root, first, body1 = files
    second, _ = _bundle(src, issues, cut=WB.fit_at + timedelta(microseconds=1))
    body2 = _read(src, second)
    assert body1 != body2
    obj1, marker, _, pin1 = receipt(root, first, body1)
    obj2, mark2, _, pin2 = receipt(root, second, body2)
    assert marker == mark2 and obj1 != obj2 and pin1 != pin2
    link, gate = os.link, Barrier(2)

    def meet_before_final(src, dst, *args, **kw):
        if Path(dst) == marker:
            gate.wait(timeout=20)
        return link(src, dst, *args, **kw)

    def submit(m):
        try:
            return publish(src, root, m)
        except INVALID:
            return None

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", meet_before_final)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = tuple(pool.map(submit, (first, second)))
    assert outcomes in ((pin1, None), (None, pin2))
    winner, loser = (0, 1) if outcomes[0] else (1, 0)
    pins = (pin1, pin2)
    bodies = (body1, body2)
    manifests = (first, second)
    assert read(root, pins[winner]) == bodies[winner]
    with pytest.raises(INVALID):
        read(root, pins[loser])
    with pytest.raises(INVALID):
        publish(src, root, manifests[loser])
    assert publish(src, root, manifests[winner]) == pins[winner]
    # Both verified contents may exist; neither object alone is a published binding.
    assert {p.name for p in root.iterdir()} == {obj1.name, obj2.name, marker.name}
    assert obj1.read_bytes() == body1 and obj2.read_bytes() == body2
    independent = publish(src, root, manifests[loser], rid="independent")
    assert read(root, independent, rid="independent") == bodies[loser]


def test_existing_unbound_corrupt_body_cannot_be_reused_or_overwritten(files):
    src, root, pin, body = files
    obj, mark, _, approval = receipt(root, pin, body)
    corrupt = b"x" * len(body)
    obj.write_bytes(corrupt)
    with pytest.raises(INVALID):
        publish(src, root, pin)
    with pytest.raises(INVALID):
        read(root, approval)
    assert obj.read_bytes() == corrupt and not mark.exists()
