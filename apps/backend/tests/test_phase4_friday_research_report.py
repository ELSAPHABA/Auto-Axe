"""Real-file acceptance for the offline, synthetic Friday report command."""

import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest
from test_phase4_weekly_correlation import US
from test_phase4_weekly_daily_issue_artifact import _fix, _utc
from test_phase4_weekly_daily_knn import _render
from test_phase4_weekly_daily_pooled_score import (
    AA,
    CUT,
    EVIDENCE,
    HOLD,
    OUTCOMES,
    RAW,
    WA,
    WB,
    A,
    B,
    _empty_pin,
    _issue,
    _pin,
)
from test_phase4_weekly_dataset import _json, _sha
from test_phase4_weekly_research import SERIES

from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.entrypoints.friday_research_report_cli import build_friday_research_report

F = Fraction
D = Decimal
COUNT_KEYS = (
    "validation_count",
    "not_yet_issued_count",
    "feature_dropped_count",
    "baseline_abstained_count",
    "knn_abstained_count",
    "paired_count",
    "unresolved_count",
    "scored_count",
)
MODULE = "autoaxe.entrypoints.friday_research_report_cli"
SRC = Path(__file__).resolve().parents[1] / "src"
PINS = ("weekly-daily-issue", "weekly-daily-outcomes", "friday-report")


def _write(root, prefix, payload):
    pin = _sha(payload)
    (root / f"{prefix}-{pin}.json").write_bytes(payload)
    return pin


def _tape(rows=OUTCOMES, series=SERIES):
    return {
        "schema": "weekly-daily-synthetic-outcomes-v1",
        "scope": "synthetic-development",
        "series_id": series,
        "rows": [_fix(q) for q in rows],
    }


def _bundle(root, issues, tape=None, cut=CUT):
    root.mkdir(exist_ok=True)
    for pin in issues:
        assert _write(root, PINS[0], pin.payload) == pin.trusted_sha256
    obj = _tape() if tape is None else tape
    raw = obj if type(obj) is bytes else _json(obj)
    tape_pin = _write(root, PINS[1], raw)
    mf = {
        "schema": "friday-research-report-input-v1",
        "scope": "synthetic-development",
        "score_at": _utc(cut),
        "issue_sha256": [p.trusted_sha256 for p in issues],
        "outcomes_sha256": tape_pin,
    }
    return _write(root, PINS[2], _json(mf)), mf


def _read(root, pin):
    return build_friday_research_report(root=root, manifest_sha256=pin)


def _cli(root, pin, cwd, *extra):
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
    env.update(PYTHONPATH=str(SRC), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-P",
            "-m",
            MODULE,
            "--root",
            str(root),
            "--manifest-sha256",
            pin,
            *extra,
        ],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
        timeout=60,
    )


def _counts(*values):
    return dict(zip(COUNT_KEYS, values, strict=True))


def _metrics(loss, accuracy):
    def show(q):
        value = format(_render(q), "f")
        return value.rstrip("0").rstrip(".") if "." in value else value

    return {
        "brier_exact": None if loss is None else f"{loss.numerator}/{loss.denominator}",
        "accuracy_exact": None
        if accuracy is None
        else f"{accuracy.numerator}/{accuracy.denominator}",
        "brier": None if loss is None else show(loss),
        "accuracy": None if accuracy is None else show(accuracy),
    }


@pytest.fixture(scope="module")
def pair():
    return _pin(_issue(A, WA)), _pin(_issue(B, WB))


def test_real_module_entrypoint_emits_literal_canonical_summary_without_writes(tmp_path, pair):
    root = tmp_path / "trusted"
    pin, mf = _bundle(root, pair)
    original = {p.name: p.read_bytes() for p in root.iterdir()}

    def fold(w, n, bl, ba, kl, ka):
        return {
            "fit_at": _utc(w.fit_at),
            "validation_end": _utc(w.validation_end),
            "counts": _counts(n, 0, 0, 0, 0, n, 0, n),
            "reason_counts": {},
            "baseline": _metrics(bl, ba),
            "knn": _metrics(kl, ka),
        }

    expected = {
        "schema": "friday-research-report-v1",
        "scope": "synthetic-development",
        "mode": "RESEARCH_EOD",
        "external_order_allowed": False,
        "series_id": SERIES,
        "target": "MONDAY_GAP",
        "calendar_version": "xnys_regular_2024_2028_reviewed_20261129",
        "score_at": _utc(CUT),
        "holdout_start": _utc(HOLD),
        "folds": [
            fold(WA, 1, F(1, 4), F(1), F(4, 9), F(0)),
            fold(WB, 3, F(2, 9), F(2, 3), F(2, 9), F(2, 3)),
        ],
        "pooled": {
            "counts": _counts(4, 0, 0, 0, 0, 4, 0, 4),
            "reason_counts": {},
            "baseline": _metrics(F(11, 48), F(3, 4)),
            "knn": _metrics(F(5, 18), F(1, 2)),
        },
    }
    body = _read(root, pin)
    assert type(body) is bytes and body == _json(expected)
    for _ in range(2):
        run = _cli(root, pin, tmp_path)
        assert run.returncode == 0, run.stderr
        assert run.stderr == b"" and run.stdout == body + b"\n"
    for forbidden in (
        pin,
        mf["outcomes_sha256"],
        *mf["issue_sha256"],
        OUTCOMES[0].ref,
        "USD",
        "neighbor",
        "feature_fixes",
        "rows",
        "fit_prices",
    ):
        assert forbidden.encode() not in body
    assert {p.name: p.read_bytes() for p in root.iterdir()} == original


def test_future_eligibility_and_outcomes_cannot_change_partial_report_bytes(tmp_path, pair):
    a, _ = pair
    cut = WB.fit_at + US
    original, ma = _bundle(tmp_path, pair, cut=cut)
    # A future validation Wednesday is now missing; one later outcome has a
    # different reference, price, and a separate file pin. None is public at cut.
    wednesday = RAW[6 * 8 + 3]
    evidence = tuple(q for q in EVIDENCE if q is not wednesday)
    different = (a, _pin(_issue(B, WB, rows=evidence)))
    marker = "synthetic-not-yet-disclosed"
    outcomes = (*OUTCOMES[:-1], replace(OUTCOMES[-1], ref=marker, price=D("83331.0991")))
    updated, mb = _bundle(tmp_path, different, _tape(outcomes), cut)
    assert (
        ma["issue_sha256"] != mb["issue_sha256"] and ma["outcomes_sha256"] != mb["outcomes_sha256"]
    )
    body = _read(tmp_path, original)
    assert _read(tmp_path, updated) == body and marker.encode() not in body and b"83331" not in body
    result = json.loads(body)
    assert result["pooled"]["counts"] == _counts(4, 2, 0, 0, 0, 2, 1, 1)
    assert result["pooled"]["reason_counts"] == {"target_unavailable_at_score": 1}
    assert "incomplete_features" not in body.decode()
    assert result["pooled"]["knn"] == _metrics(F(4, 9), F(0))


def test_due_drop_abstention_unknown_and_pending_have_separate_visible_totals(tmp_path):
    wa = BaselineWindow(AA[4].cutoff, AA[7].cutoff)
    wb = BaselineWindow(AA[7].cutoff, AA[8].cutoff + US)
    rows = tuple(q for q in EVIDENCE if q is not RAW[6 * 8 + 3])
    issues = (_pin(_issue(AA[:7], wa, rows=rows)), _pin(_issue((*AA[:2], *AA[7:9]), wb, rows=rows)))
    pin, _ = _bundle(tmp_path, issues, _tape(OUTCOMES[:1]), AA[7].cutoff + US)
    r = json.loads(_read(tmp_path, pin))
    left, right = r["folds"]
    assert left["counts"] == _counts(3, 0, 1, 0, 0, 2, 1, 1)
    assert right["counts"] == _counts(2, 1, 0, 0, 1, 0, 0, 0)
    assert right["baseline"] == right["knn"] == _metrics(None, None)
    assert left["reason_counts"] == {"incomplete_features": 1, "target_unavailable_at_score": 1}
    assert right["reason_counts"] == {"insufficient_training_rows": 1}
    assert r["pooled"]["reason_counts"] == {**left["reason_counts"], **right["reason_counts"]}
    assert r["pooled"]["counts"] == _counts(5, 1, 1, 0, 1, 2, 1, 1)
    assert r["pooled"]["baseline"] == _metrics(F(1, 4), F(1))
    assert r["pooled"]["knn"] == _metrics(F(4, 9), F(0))


@pytest.mark.parametrize("price,up", [("1E+128", True), ("1E-128", False)])
def test_expanded_outcome_price_survives_s03_validation(tmp_path, pair, price, up):
    q = replace(OUTCOMES[0], price=D(price))
    obj = _tape((q,))
    assert len(obj["rows"][0]["price"]) in (129, 130)
    pin, _ = _bundle(tmp_path, pair, obj)
    p = json.loads(_read(tmp_path, pin))["pooled"]
    assert p["counts"] == _counts(4, 0, 0, 0, 0, 4, 3, 1)
    assert p["baseline"] == _metrics(F(1, 4), F(not up))
    assert p["knn"] == _metrics(F(1, 9) if up else F(4, 9), F(up))


def test_future_invalidation_is_ignored_until_its_second_clock_is_due(tmp_path, pair):
    old = OUTCOMES[-1]
    t = old.event_at + timedelta(hours=2)
    withdrawn = replace(
        old, revision=2, ref="later-synthetic-invalidation", final=False, ingested_at=t
    )
    tape = _tape((*OUTCOMES, withdrawn))
    before, _ = _bundle(tmp_path, pair, tape, t - US)
    at, _ = _bundle(tmp_path, pair, tape, t)
    r0 = json.loads(_read(tmp_path, before))["pooled"]
    r1 = json.loads(_read(tmp_path, at))["pooled"]
    assert r0["counts"] == _counts(4, 0, 0, 0, 0, 4, 0, 4)
    assert r1["counts"] == _counts(4, 0, 0, 0, 0, 4, 1, 3)
    assert r1["reason_counts"] == {"target_unavailable_at_score": 1}
    assert withdrawn.ref.encode() not in _read(tmp_path, at)


def test_empty_outcomes_are_unknown_not_zero_and_a_utf8_series_name_stays_literal(tmp_path):
    series = "합성-Friday-雪"
    data = tuple(replace(q, series_id=series) for q in EVIDENCE)
    issues = (
        _pin(_issue(A, WA, rows=data, series=series)),
        _pin(_issue(B, WB, rows=data, series=series)),
    )
    pin, _ = _bundle(tmp_path, issues, _tape((), series))
    body = _read(tmp_path, pin)
    assert series.encode("utf-8") in body
    r = json.loads(body)
    assert r["series_id"] == series and r["pooled"]["counts"] == _counts(4, 0, 0, 0, 0, 4, 4, 0)
    assert r["pooled"]["knn"] == r["pooled"]["baseline"] == _metrics(None, None)
    wrong, _ = _bundle(tmp_path, issues, _tape((), SERIES))
    with pytest.raises(ValueError):
        _read(tmp_path, wrong)


@pytest.mark.parametrize(
    "kind",
    [
        "wrong-schema",
        "wrong-scope",
        "missing",
        "extra",
        "issue-section-type",
        "empty-pins",
        "repeated-pin",
        "pin-case",
        "pin-not-hex",
        "path-like-pin",
        "score-offset",
        "score-naive",
        "at-fit",
        "at-holdout",
        "wrong-order",
        "duplicate-key",
        "trailing-lf",
        "bad-utf8",
        "bom",
        "oversize",
    ],
)
def test_invalid_manifest_is_rejected_even_with_its_own_correct_byte_pin(tmp_path, pair, kind):
    _, m = _bundle(tmp_path, pair)
    if kind == "wrong-schema":
        m["schema"] = "v0"
    elif kind == "wrong-scope":
        m["scope"] = "other"
    elif kind == "missing":
        del m["outcomes_sha256"]
    elif kind == "extra":
        m["unexpected_file"] = "unused-local-fixture"
    elif kind == "issue-section-type":
        m["issue_sha256"] = m["issue_sha256"][0]
    elif kind == "empty-pins":
        m["issue_sha256"] = []
    elif kind == "repeated-pin":
        m["issue_sha256"] *= 2
    elif kind == "pin-case":
        m["issue_sha256"][0] = m["issue_sha256"][0].upper()
    elif kind == "pin-not-hex":
        m["outcomes_sha256"] = "q" * 64
    elif kind == "path-like-pin":
        m["outcomes_sha256"] = "../unused-local-fixture"
    elif kind == "score-offset":
        m["score_at"] = m["score_at"].replace("Z", "+00:00")
    elif kind == "score-naive":
        m["score_at"] = m["score_at"][:-1]
    elif kind == "at-fit":
        m["score_at"] = _utc(WB.fit_at)
    elif kind == "at-holdout":
        m["score_at"] = _utc(HOLD)
    elif kind == "wrong-order":
        m["issue_sha256"].reverse()
    raw = _json(m)
    if kind == "duplicate-key":
        raw = raw.replace(b'"score_at":', b'"score_at":"duplicate","score_at":', 1)
    elif kind == "trailing-lf":
        raw += b"\n"
    elif kind == "bad-utf8":
        raw = b"\xff{}"
    elif kind == "bom":
        raw = b"\xef\xbb\xbf" + raw
    elif kind == "oversize":
        raw = b" " * (64 * 1024) + b"{}"
    pin = _write(tmp_path, PINS[2], raw)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, pin)


@pytest.mark.parametrize(
    "kind",
    [
        "schema",
        "scope",
        "extra",
        "wrong-series-header",
        "row-series",
        "row-extra",
        "missing-ref",
        "blank-ref",
        "oversized-ref",
        "boolean-revision",
        "revision-cap",
        "zero-revision",
        "integer-final",
        "noncanonical-time",
        "clock-before-event",
        "zero-price",
        "negative-price",
        "noncanonical-price",
        "price-exponent",
        "native-number",
        "max-exponent",
        "duplicate-key",
        "trailing-line",
        "bad-utf8",
    ],
)
def test_outcome_wire_is_typed_canonical_and_bound_to_the_frozen_series(tmp_path, pair, kind):
    obj = _tape()
    q = obj["rows"][0]
    if kind == "schema":
        obj["schema"] = "v0"
    elif kind == "scope":
        obj["scope"] = "other"
    elif kind == "extra":
        obj["additional"] = None
    elif kind == "wrong-series-header":
        obj["series_id"] = "not-pinned"
    elif kind == "row-series":
        q["series_id"] = "not-pinned"
    elif kind == "row-extra":
        q["additional"] = 1
    elif kind == "missing-ref":
        del q["ref"]
    elif kind == "blank-ref":
        q["ref"] = " "
    elif kind == "oversized-ref":
        q["ref"] = "A" * 4097
    elif kind == "boolean-revision":
        q["revision"] = True
    elif kind == "revision-cap":
        q["revision"] = 2**53
    elif kind == "zero-revision":
        q["revision"] = 0
    elif kind == "integer-final":
        q["final"] = 1
    elif kind == "noncanonical-time":
        q["available_at"] = q["event_at"].replace("Z", "+00:00")
    elif kind == "clock-before-event":
        q["ingested_at"] = _utc(OUTCOMES[0].event_at - US)
    elif kind == "zero-price":
        q["price"] = "0"
    elif kind == "negative-price":
        q["price"] = "-1"
    elif kind == "noncanonical-price":
        q["price"] = "01.00"
    elif kind == "price-exponent":
        q["price"] = "1E+1"
    elif kind == "native-number":
        q["price"] = 1
    elif kind == "max-exponent":
        q["price"] = "1" + "0" * 129
    raw = _json(obj)
    if kind == "duplicate-key":
        raw = raw.replace(b'"final":true', b'"final":false,"final":true', 1)
    elif kind == "trailing-line":
        raw += b"\n"
    elif kind == "bad-utf8":
        raw = b"\xff"
    pin, _ = _bundle(tmp_path, pair, raw)
    with pytest.raises(ValueError):
        _read(tmp_path, pin)


@pytest.mark.parametrize("part", ["manifest", "issue", "outcomes"])
def test_single_tampered_file_does_not_emit_a_partial_second_fold_report(tmp_path, pair, part):
    root = tmp_path / "trusted"
    pin, mf = _bundle(root, pair)
    selected = {
        "manifest": (PINS[2], pin),
        "issue": (PINS[0], mf["issue_sha256"][1]),
        "outcomes": (PINS[1], mf["outcomes_sha256"]),
    }[part]
    path = root / f"{selected[0]}-{selected[1]}.json"
    # A different but still canonical JSON document is not the one that was pinned.
    path.write_bytes(_json({"private-fixture-marker": "not for stderr"}))
    run = _cli(root, pin, tmp_path)
    assert run.returncode == 2 and run.stdout == b"" and run.stderr.strip()
    assert not any(
        v in run.stderr
        for v in (b"Traceback", b"private-fixture-marker", os.fsencode(root), pin.encode())
    )


@pytest.mark.parametrize(
    "kind",
    [
        "missing-root",
        "root-is-file",
        "missing-manifest",
        "missing-issue",
        "missing-outcomes",
        "directory-as-leaf",
        "untrusted-name",
    ],
)
def test_only_generated_names_under_the_supplied_trusted_directory_are_read(tmp_path, pair, kind):
    root = tmp_path / "trusted"
    pin, mf = _bundle(root, pair)
    if kind == "missing-root":
        root = tmp_path / "absent"
    elif kind == "root-is-file":
        root = root / f"{PINS[2]}-{pin}.json"
    elif kind == "missing-manifest":
        (root / f"{PINS[2]}-{pin}.json").unlink()
    elif kind == "missing-issue":
        (root / f"{PINS[0]}-{mf['issue_sha256'][0]}.json").unlink()
    elif kind == "missing-outcomes":
        (root / f"{PINS[1]}-{mf['outcomes_sha256']}.json").unlink()
    elif kind == "directory-as-leaf":
        path = root / f"{PINS[1]}-{mf['outcomes_sha256']}.json"
        path.unlink()
        path.mkdir()
    elif kind == "untrusted-name":
        pin = "../trusted/" + f"{PINS[2]}-{pin}.json"
    with pytest.raises((ValueError, OSError)):
        _read(root, pin)


def test_hard_link_is_not_an_independent_trusted_leaf(tmp_path, pair):
    root = tmp_path / "trusted"
    pin, mf = _bundle(root, pair)
    leaf = root / f"{PINS[1]}-{mf['outcomes_sha256']}.json"
    os.link(leaf, tmp_path / "other-fixture-copy")
    assert leaf.stat().st_nlink > 1
    with pytest.raises((ValueError, OSError)):
        _read(root, pin)


@pytest.mark.parametrize("which", ["root", "leaf"])
def test_linked_root_and_leaf_are_not_followed_to_another_test_fixture(tmp_path, pair, which):
    root = tmp_path / "trusted"
    pin, mf = _bundle(root, pair)
    if which == "root":
        target, link = root, tmp_path / "alias"
        root = link
    else:
        link = root / f"{PINS[0]}-{mf['issue_sha256'][0]}.json"
        target = tmp_path / "original-receipt"
        link.rename(target)
    junction = False
    try:
        link.symlink_to(target, target_is_directory=which == "root")
    except OSError as e:
        if os.name != "nt" or getattr(e, "winerror", None) != 1314:
            raise
        # Restricted Windows accounts cannot make a filesystem symlink. Exercise
        # real reparse-point rejection without asking for elevated privileges.
        # The leaf is a directory junction here, not a claim about file symlinks.
        if which == "leaf":
            target = tmp_path / "other-fixture-dir"
            target.mkdir()
        link_name = link.relative_to(tmp_path)
        target_name = target.relative_to(tmp_path)
        p = subprocess.run(
            [os.environ["COMSPEC"], "/d", "/c", "mklink", "/J", str(link_name), str(target_name)],
            cwd=tmp_path,
            capture_output=True,
            check=False,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        assert p.returncode == 0, (p.stdout, p.stderr)
        assert link.is_junction() and link.resolve() == target.resolve()
        junction = True
    try:
        with pytest.raises((ValueError, OSError)):
            _read(root, pin)
    finally:
        if junction:
            link.rmdir()  # Remove just our junction; its target stays untouched.
            assert target.is_dir()


def test_limits_on_real_folder_issue_count_and_outcome_row_count(tmp_path):
    start = WA.fit_at - timedelta(days=2)
    pins = tuple(_empty_pin(start + i * US, start + (i + 1) * US) for i in range(33))
    q = _fix(OUTCOMES[0])
    tape = _tape(())
    tape["rows"] = [dict(q, revision=i + 1) for i in range(8192)]
    pin, _ = _bundle(tmp_path, pins[:32], tape)
    got = json.loads(_read(tmp_path, pin))
    assert len(got["folds"]) == 32 and got["pooled"]["counts"] == _counts(0, 0, 0, 0, 0, 0, 0, 0)
    extra_fold, _ = _bundle(tmp_path, pins, tape)
    with pytest.raises(ValueError):
        _read(tmp_path, extra_fold)
    tape["rows"].append(dict(q, revision=8193))
    extra_row, _ = _bundle(tmp_path, pins[:32], tape)
    with pytest.raises(ValueError):
        _read(tmp_path, extra_row)


def test_exactly_8_mib_canonical_outcome_file_succeeds_one_extra_byte_fails(tmp_path):
    receipt = _empty_pin(WA.fit_at, WA.validation_end)
    obj = _tape(())
    q = _fix(OUTCOMES[0])
    obj["rows"] = [dict(q, ref=f"{i:04}" + "x" * 4092, revision=i + 1) for i in range(2000)]
    remaining = len(_json(obj)) - 8 * 1024 * 1024
    assert remaining > 0
    for row in obj["rows"]:
        take = min(len(row["ref"]) - 12, remaining)
        row["ref"] = row["ref"][:-take]
        remaining -= take
        if not remaining:
            break
    assert not remaining and len(_json(obj)) == 8 * 1024 * 1024
    pin, _ = _bundle(tmp_path, (receipt,), obj)
    assert json.loads(_read(tmp_path, pin))["pooled"]["counts"] == _counts(0, 0, 0, 0, 0, 0, 0, 0)
    obj["rows"][0]["ref"] += "x"
    assert len(_json(obj)) == 8 * 1024 * 1024 + 1
    too_large, _ = _bundle(tmp_path, (receipt,), obj)
    with pytest.raises((ValueError, OSError)):
        _read(tmp_path, too_large)


@pytest.mark.parametrize("case", ["bad-pin", "unknown-flag", "duplicate-root", "duplicate-pin"])
def test_argument_errors_are_generic_and_never_echo_a_private_path_or_value(tmp_path, pair, case):
    root = tmp_path / "private-fixture-path-not-to-disclose"
    pin, _ = _bundle(root, pair)
    bad = "fixture-argument-not-to-disclose"
    variants = {
        "bad-pin": (bad, ()),
        "unknown-flag": (pin, ("--" + bad,)),
        "duplicate-root": (pin, ("--root", str(root))),
        "duplicate-pin": (pin, ("--manifest-sha256", bad)),
    }
    sent, extra = variants[case]
    run = _cli(root, sent, tmp_path, *extra)
    assert run.returncode == 2 and run.stdout == b"" and run.stderr.strip()
    assert all(
        x not in run.stderr for x in (bad.encode(), root.name.encode(), pin.encode(), b"Traceback")
    )


def test_all_pinned_issue_scopes_are_checked_before_touching_the_outcome_file(
    tmp_path, pair, monkeypatch
):
    one, _ = pair
    foreign = tuple(replace(q, currency="EUR") for q in EVIDENCE)
    other = _pin(_issue(B, WB, rows=foreign))
    pin, _ = _bundle(tmp_path, (one, other))
    original_open, original_lstat = Path.open, Path.lstat

    def deny_outcome(fn):
        def guard(p, *args, **kwargs):
            if p.name.startswith("weekly-daily-outcomes-"):
                pytest.fail("a cross-scope report touched the outcome tape")
            return fn(p, *args, **kwargs)

        return guard

    monkeypatch.setattr(Path, "open", deny_outcome(original_open))
    monkeypatch.setattr(Path, "lstat", deny_outcome(original_lstat))
    with pytest.raises(ValueError):
        _read(tmp_path, pin)
