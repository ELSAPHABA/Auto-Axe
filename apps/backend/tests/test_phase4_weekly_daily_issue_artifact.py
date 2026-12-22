"""Pinned synthetic issue receipts, checked independently of training and outcome tapes."""

import base64
import json
import subprocess
import sys
from dataclasses import FrozenInstanceError, asdict, replace
from datetime import UTC
from decimal import Decimal
from pathlib import Path

import pytest
from test_phase4_weekly_correlation import US
from test_phase4_weekly_daily_model_compare import (
    ANCHORS,
    C1,
    C2,
    FEATURE_TAPE,
    FULL_CUT,
    O1,
    O2,
    RAW,
    VAL2,
    _issue,
    _score,
)
from test_phase4_weekly_daily_scaler import _numeric_tape
from test_phase4_weekly_dataset import _json, _sha

from autoaxe.domain.weekly_daily_issue_artifact import (
    freeze_weekly_daily_issue,
    score_weekly_daily_issue_artifact,
)

D = Decimal
GOLDEN = (
    b'{"basis":null,"calendar_version":"xnys_regular_2024_2028_reviewed_20261129",'
    b'"fit_at":"2024-04-19T20:00:00Z","holdout_start":"2024-05-24T20:00:00Z",'
    b'"k":3,"knn_version":"weekly-daily-knn-k3-v1",'
    b'"policy_version":"friday-anchor-independent-monday-labels-v1","rows":[],'
    b'"scaler_version":"weekly-daily-population-scaler-v1","schema":"weekly-daily-issue-v1",'
    b'"scope":"synthetic-development","series_id":"fixture-series","target":"MONDAY_GAP",'
    b'"train_count":0,"up_count":0,"validation_end":"2024-05-10T20:00:00Z"}'
)
GOLDEN_SHA = "e5693793025a6d159deab64e474ad657a7418653d612a6e07bdb3ee1618da392"


def _utc(stamp):
    return stamp.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _fix(q):
    value = format(q.price, "f")
    return dict(
        series_id=q.series_id,
        ref=q.ref,
        revision=q.revision,
        event_at=_utc(q.event_at),
        available_at=_utc(q.available_at),
        ingested_at=_utc(q.ingested_at),
        price=value.rstrip("0").rstrip(".") if "." in value else value,
        currency=q.currency,
        adjustment=q.adjustment,
        generation=q.generation,
        final=q.final,
    )


def _replay(payload, rows=(), cut=FULL_CUT, pin=None):
    return score_weekly_daily_issue_artifact(
        payload=payload,
        trusted_sha256=_sha(payload) if pin is None else pin,
        score_at=cut,
        rows=rows,
    )


@pytest.fixture(scope="module")
def issued():
    issue = _issue()
    return issue, freeze_weekly_daily_issue(issue=issue)


def test_canonical_empty_golden_receipt_is_fully_specified_in_literal_bytes():
    issue = _issue(rows=(), anchors=())
    stage = freeze_weekly_daily_issue(issue=issue)
    assert type(stage.payload) is bytes and len(stage.payload) == 502
    assert stage.payload == GOLDEN and stage.sha256 == GOLDEN_SHA == _sha(GOLDEN)
    assert _replay(GOLDEN, pin=GOLDEN_SHA) == _score(issue)
    with pytest.raises(FrozenInstanceError):
        stage.payload = b""


def test_wire_binds_the_exact_schema_but_omits_unused_training_and_validation_truth(issued):
    issue, stage = issued
    want = json.loads(GOLDEN)
    want.update(basis=["fixture-series", "USD", "split", "v1"], train_count=4, up_count=2)
    for p in issue.knn.predictions:
        neighbors = []
        for n in p.neighbors:
            d = n.distance_squared
            neighbors.append(
                dict(
                    friday=n.anchor.friday.isoformat(),
                    cutoff=_utc(n.anchor.cutoff),
                    feature_refs=list(n.feature_refs),
                    label_refs=list(n.label_refs),
                    known_at=_utc(n.known_at),
                    up=n.up,
                    distance_squared=[format(d.numerator, "x"), format(d.denominator, "x")],
                )
            )
        want["rows"].append(
            dict(
                friday=p.anchor.friday.isoformat(),
                cutoff=_utc(p.anchor.cutoff),
                status="ISSUED",
                reason=None,
                feature_refs=[f.ref for f in p.feature_fixes],
                friday_fix=_fix(p.feature_fixes[-1]),
                neighbors=neighbors,
            )
        )
    assert stage.payload == _json(want) and stage.sha256 == _sha(_json(want))
    assert not stage.payload.endswith(b"\n") and all(
        r.ref.encode() not in stage.payload for r in (O1, O2, C1, C2)
    )
    # No feature matrix, training prices, training labels, held-out truth, or fitted scaler
    # appears outside the exact whitelist just checked.
    assert freeze_weekly_daily_issue(issue=_issue(RAW[::-1], ANCHORS[::-1])) == stage
    for cut, tape in ((VAL2.cutoff - US, (O1, O2)), (FULL_CUT, (O2, O1)), (FULL_CUT, ())):
        assert _replay(stage.payload, tape, cut, stage.sha256) == _score(issue, tape, cut)


@pytest.mark.parametrize("target", ["MONDAY_GAP", "MONDAY_CLOSE", "MONDAY_INTRADAY"])
def test_target_pin_and_frozen_origins_replay_without_any_friday_prices(target):
    issue = _issue(target=target)
    stage = freeze_weekly_daily_issue(issue=issue)
    available = (C1, C2, O1, O2)
    expected = _score(issue, available)
    assert _replay(stage.payload, available, pin=stage.sha256) == expected
    for row in expected.rows:
        assert row.label.target_id == target
    # Different score-only facts are allowed; they cannot alter the preexisting bytes.
    changed = (C1, C2, replace(O1, price=D(1)), replace(O2, price=D(999)))
    assert _replay(stage.payload, changed, pin=stage.sha256) == _score(issue, changed)
    assert stage == freeze_weekly_daily_issue(issue=issue)


def test_feature_drop_and_abstention_have_no_later_truth_and_no_silent_vote():
    absent = tuple(f for f in FEATURE_TAPE if f is not RAW[43])
    for n in (0, 2, 4):
        issue = _issue(absent, (*ANCHORS[:n], *ANCHORS[4:]))
        stage = freeze_weekly_daily_issue(issue=issue)
        first, second = json.loads(stage.payload)["rows"]
        assert (
            second["status"],
            second["reason"],
            second["feature_refs"],
            second["friday_fix"],
            second["neighbors"],
        ) == ("FEATURE_DROPPED", "incomplete_features", [], None, [])
        if n < 3:
            assert (first["status"], first["reason"], first["neighbors"]) == (
                "ABSTAINED",
                "insufficient_training_rows",
                [],
            )
            assert len(first["feature_refs"]) == 6 and first["friday_fix"] == _fix(RAW[37])
        truth = (O1, O2, replace(O2, ref="conflicting-unissued"))
        early = _replay(stage.payload, truth, VAL2.cutoff - US, stage.sha256)
        late = _replay(stage.payload, truth, FULL_CUT, stage.sha256)
        assert early == _score(issue, truth, VAL2.cutoff - US) and late == _score(issue, truth)
        assert early.rows[1].status == "NOT_YET_ISSUED" and late.rows[1].status == "FEATURE_DROPPED"
        assert early.rows[1].reason is None and early.rows[1].label is None


@pytest.mark.parametrize("price", ["1E+128", "1E-128"])
def test_admitted_extreme_prices_survive_expansion_to_129_or_130_characters(price):
    old = RAW[37]
    val = replace(old, price=D(price))
    issue = _issue(tuple(val if q is old else q for q in FEATURE_TAPE))
    stage = freeze_weekly_daily_issue(issue=issue)
    token = json.loads(stage.payload)["rows"][0]["friday_fix"]["price"]
    assert token == format(val.price, "f") and len(token) in (129, 130)
    assert _replay(stage.payload, (O1, O2), pin=stage.sha256) == _score(issue, (O1, O2))


def test_unicode_refs_are_compact_utf8_and_bounded_in_bytes_not_character_count():
    original = RAW[37]
    for ref in ('금요일\u2028눈\n"', "é" * 2048, "é" * 2048 + "a"):
        rewritten = replace(original, ref=ref)
        issue = _issue(tuple(rewritten if q is original else q for q in FEATURE_TAPE))
        if len(ref.encode("utf-8")) > 4096:
            with pytest.raises(ValueError):
                freeze_weekly_daily_issue(issue=issue)
        else:
            stage = freeze_weekly_daily_issue(issue=issue)
            assert ref.split("\n")[0].encode() in stage.payload
            assert json.loads(stage.payload)["rows"][0]["feature_refs"][-1] == ref
            assert _replay(stage.payload, (O1,), pin=stage.sha256) == _score(issue, (O1,))


def test_real_raw_neighbor_distance_larger_than_python_decimal_int_limit_uses_exact_hex():
    tape, anchors, plan = _numeric_tape(41)
    issue = _issue(tape, anchors, plan)
    stage = freeze_weekly_daily_issue(issue=issue)
    raw = json.loads(stage.payload)
    assert raw["rows"][0]["reason"] == "validation_numeric_limit"
    ns = raw["rows"][1]["neighbors"]
    assert ns[0]["distance_squared"] == ["0", "1"]
    assert max(len(h) for n in ns for h in n["distance_squared"]) > 4000
    # More than 16,000 genuine bits (over 4,800 decimal digits) in an admitted vote.
    for n, proof in zip(ns, issue.knn.predictions[1].neighbors, strict=True):
        parts = n["distance_squared"]
        assert parts == [
            format(proof.distance_squared.numerator, "x"),
            format(proof.distance_squared.denominator, "x"),
        ]
    cut = plan.holdout_start - US
    assert _replay(stage.payload, tape, cut, stage.sha256) == _score(issue, tape, cut)


def test_native_payload_size_pin_and_noncanonical_json_are_not_accepted(issued):
    _, stage = issued
    for invalid in (bytearray(stage.payload), memoryview(stage.payload), stage.payload.decode()):
        with pytest.raises(ValueError):
            _replay(invalid, pin=stage.sha256)
    for pin in (
        stage.sha256.upper(),
        "z" * 64,
        "",
        "0" * 63,
        "0" * 65,
        stage.sha256.encode(),
        "0" * 64,
    ):
        with pytest.raises(ValueError):
            _replay(stage.payload, pin=pin)
    duplicate = stage.payload.replace(b'"k":3,', b'"k":3,"k":3,', 1)
    assert duplicate != stage.payload
    for invalid in (
        b"",
        b"x" * (8 * 1024 * 1024 + 1),
        stage.payload + b"\n",
        b"\xef\xbb\xbf" + stage.payload,
        b"\xff",
        b"{",
        duplicate,
        json.dumps(json.loads(stage.payload)).encode(),
    ):
        with pytest.raises(ValueError):
            _replay(invalid)


def _invalid(obj, kind):
    r, s = obj["rows"]
    f = r["friday_fix"]
    n = r["neighbors"][0]
    if kind == "extra":
        obj["unexpected"] = None
    elif kind == "missing":
        del obj["basis"]
    elif kind == "wrong-version":
        obj["scaler_version"] = "v2"
    elif kind == "bool-k":
        obj["k"] = True
    elif kind == "up-more-than-n":
        obj["up_count"] = 5
    elif kind == "calendar":
        obj["calendar_version"] = "other"
    elif kind == "budget":
        obj["train_count"] = 1023
    elif kind == "excess-known-ups":
        obj["up_count"] = 1
    elif kind == "excess-known-downs":
        obj["up_count"] = 3
    elif kind == "wrong-basis":
        obj["basis"][1] = "EUR"
    elif kind == "window":
        obj["holdout_start"] = obj["fit_at"]
    elif kind == "order":
        obj["rows"].reverse()
    elif kind == "same-anchor":
        obj["rows"][1] = r
    elif kind == "foreign-row-key":
        r["future_label"] = 1
    elif kind == "issued-reason":
        r["reason"] = "incomplete_features"
    elif kind == "non-friday":
        r["friday"] = "2024-04-18"
    elif kind == "noncanonical-time":
        r["cutoff"] = r["cutoff"].replace("Z", "+00:00")
    elif kind == "refs":
        r["feature_refs"].pop()
    elif kind == "friday-ref":
        r["feature_refs"][-1] = "different"
    elif kind == "ref-bytes":
        r["feature_refs"][0] = "é" * 2049
    elif kind == "too-late":
        f["ingested_at"] = _utc(ANCHORS[4].cutoff + US)
    elif kind == "not-rth":
        f["event_at"] = _utc(ANCHORS[4].cutoff - US)
    elif kind == "provisional":
        f["final"] = False
    elif kind == "boolean-revision":
        f["revision"] = True
    elif kind == "revision-cap":
        f["revision"] = 2**53
    elif kind == "wrong-currency":
        f["currency"] = "EUR"
    elif kind == "noncanonical-price":
        f["price"] = "01.00"
    elif kind == "invalid-price":
        f["price"] = "-1"
    elif kind == "two-neighbors":
        r["neighbors"].pop()
    elif kind == "repeat-neighbor":
        r["neighbors"][2] = n
    elif kind == "distance-order":
        r["neighbors"].reverse()
    elif kind == "distance-object":
        n["distance_squared"] = {"num": "0", "den": "1"}
    elif kind == "distance-zero-denom":
        n["distance_squared"] = ["1", "0"]
    elif kind == "distance-unreduced":
        n["distance_squared"] = ["2", "2"]
    elif kind == "distance-big":
        n["distance_squared"] = ["1" + "0" * 8192, "1"]
    elif kind == "distance-prefix":
        n["distance_squared"] = ["0x1", "2"]
    elif kind == "distance-negative":
        n["distance_squared"] = ["-1", "2"]
    elif kind == "distance-capitals":
        n["distance_squared"] = ["F", "2"]
    elif kind == "distance-leading-zero":
        n["distance_squared"] = ["01", "2"]
    elif kind == "unmatured":
        n["known_at"] = obj["fit_at"]
    elif kind == "pre-release":
        n["known_at"] = n["cutoff"]
    elif kind == "bad-label-ref":
        n["label_refs"][0] = "different-origin"
    elif kind == "nonboolean-up":
        n["up"] = int(n["up"])
    elif kind == "repeated-provenance":
        seen = {z["friday"] for z in r["neighbors"]}
        repeated = next(z for z in s["neighbors"] if z["friday"] in seen)
        repeated["feature_refs"][1] = "not-the-same-receipt"
    else:
        raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind",
    (
        "extra missing wrong-version bool-k up-more-than-n calendar budget excess-known-ups "
        "excess-known-downs wrong-basis window order same-anchor foreign-row-key issued-reason "
        "non-friday noncanonical-time refs friday-ref ref-bytes too-late not-rth provisional "
        "boolean-revision revision-cap wrong-currency noncanonical-price invalid-price "
        "two-neighbors "
        "repeat-neighbor distance-order distance-object distance-zero-denom distance-unreduced "
        "distance-big distance-prefix distance-negative distance-capitals distance-leading-zero "
        "unmatured pre-release bad-label-ref nonboolean-up repeated-provenance"
    ).split(),
)
def test_inconsistent_wire_is_rejected_even_when_its_literal_pin_matches(issued, kind):
    _, stage = issued
    obj = json.loads(stage.payload)
    _invalid(obj, kind)
    changed = _json(obj)
    assert changed != stage.payload
    with pytest.raises(ValueError):
        _replay(changed, pin=_sha(changed))


COLD = """
import base64, importlib, json, sys
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
sys.path.insert(0,sys.argv[1])
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.weekly_daily_issue_artifact import score_weekly_daily_issue_artifact

def forbidden(*a,**kw):
    raise AssertionError('a cold score must not rebuild forecast features or fit or rank')

for module in ('weekly_daily_feature_fold','weekly_daily_scaler','weekly_daily_knn',
               'weekly_daily_comparison','weekly_daily_issue_artifact'):
    mod=importlib.import_module('autoaxe.domain.'+module)
    for name in ('build_weekly_daily_feature_fold','build_weekly_daily_returns',
                 'prepare_weekly_daily_scaling','predict_weekly_daily_knn','_neighbors','_distance',
                 'issue_weekly_daily_comparison','resolve_weekly_inputs'):
        if name == '_distance' and module != 'weekly_daily_knn':
            continue  # Wire distance decoding is not fitting or recomputing a distance.
        if hasattr(mod,name):
            setattr(mod,name,forbidden)
assert not any(name.startswith('test_phase4_') for name in sys.modules)
wire=json.load(sys.stdin)
assert set(wire)=={'payload','separate_pin','cuts','monday_outcomes'}
outcomes=[]
for q in wire['monday_outcomes']:
    q['price']=Decimal(q['price'])
    for k in ('event_at','available_at','ingested_at'):
        q[k]=datetime.fromisoformat(q[k])
    assert q['event_at'].weekday()==0
    outcomes.append(PriceFix(**q))
result=[asdict(score_weekly_daily_issue_artifact(payload=base64.b64decode(wire['payload']),
    trusted_sha256=wire['separate_pin'],score_at=datetime.fromisoformat(t),rows=outcomes))
    for t in wire['cuts']]
print(json.dumps(result,sort_keys=True,default=str))
"""


def test_fresh_interpreter_scores_with_only_pinned_bytes_and_monday_outcomes(issued, tmp_path):
    issue, stage = issued
    cuts = (VAL2.cutoff - US, VAL2.cutoff, FULL_CUT)
    outcomes = (O1, O2)
    packet = dict(
        payload=base64.b64encode(stage.payload).decode("ascii"),
        separate_pin=stage.sha256,
        cuts=[_utc(t) for t in cuts],
        monday_outcomes=[_fix(q) for q in outcomes],
    )
    src = Path(__file__).resolve().parents[1] / "src"
    p = subprocess.run(
        [sys.executable, "-I", "-B", "-c", COLD, str(src)],
        input=json.dumps(packet),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert p.returncode == 0, p.stderr
    want = json.loads(json.dumps([asdict(_score(issue, outcomes, t)) for t in cuts], default=str))
    assert json.loads(p.stdout) == want
    assert want[0]["rows"][-1]["status"] == "NOT_YET_ISSUED"
    assert want[1]["rows"][-1]["status"] == "UNRESOLVED"
    assert want[-1]["knn"]["brier_exact"] == "1/9"
