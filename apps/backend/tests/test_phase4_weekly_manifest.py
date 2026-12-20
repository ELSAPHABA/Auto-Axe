"""Synthetic cutoff manifest evidence; no stored dataset or provider dependency."""

import json
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal, localcontext
from hashlib import sha256

import pytest
from test_phase4_weekly_research import FRI, LATE, MON_CLOSE, MON_OPEN, OPEN_FIX, SERIES, C, F

from autoaxe.domain.weekly_manifest import build_weekly_manifest, replay_weekly_manifest

CUT = MON_CLOSE + LATE
ROWS = (F, OPEN_FIX, C)


def build(rows=ROWS, cutoff=CUT):
    return build_weekly_manifest(FRI.date(), SERIES, FRI, cutoff, rows)


def test_equal_bytes_for_permutations_and_equivalent_clocks():
    a = build()
    with localcontext() as ctx:
        ctx.prec = 5
        offset = timezone(timedelta(hours=-4))
        b = build_weekly_manifest(
            FRI.date(),
            SERIES,
            FRI.astimezone(offset),
            CUT.astimezone(offset),
            (replace(C, price=Decimal("88.000")), OPEN_FIX, F, F),
        )
    assert a == b
    assert sha256(a.canonical_json.encode()).hexdigest() == a.sha256
    assert replay_weekly_manifest(a, a.sha256, FRI.date(), SERIES, FRI, CUT, ROWS) == a


def test_out_of_cut_sources_do_not_leak_into_manifest_or_rewrite_friday():
    early = build(cutoff=MON_OPEN)
    early_json = json.loads(early.canonical_json)
    assert early_json["label_view"]["monday_close"] is None
    assert [x["target_id"] for x in early_json["label_view"]["labels"]] == ["MONDAY_GAP"]
    assert "monday-close" not in early.canonical_json
    late = replace(F, revision=2, ref="late-friday", available_at=MON_OPEN, price=Decimal("5"))
    future = replace(C, revision=2, ref="future", ingested_at=CUT + LATE)
    other = replace(C, series_id="fixture-alternative", ref="other")
    assert early == build((other, late, future, *ROWS), MON_OPEN)
    final = build((other, late, future, *ROWS))
    assert final == build()
    final_json = json.loads(final.canonical_json)
    assert final_json["feature"] == early_json["feature"]
    assert final_json["feature_sha256"] == early_json["feature_sha256"]
    assert early.sha256 != final.sha256
    assert final_json["label_view"]["monday_close"]["ingested_at"] == "2026-03-09T20:00:02Z"


@pytest.mark.parametrize("field", ["price", "ref"])
def test_mutated_artifact_or_admitted_evidence_is_rejected(field):
    original = build()
    raw = json.loads(original.canonical_json)
    raw["label_view"]["monday_close"][field] = "9" if field == "price" else "wrong"
    edit = replace(original, canonical_json=json.dumps(raw))
    value = Decimal("9") if field == "price" else "wrong"
    changed = (F, OPEN_FIX, replace(C, **{field: value}))
    with pytest.raises(ValueError, match="pinned evidence"):
        replay_weekly_manifest(edit, original.sha256, FRI.date(), SERIES, FRI, CUT, ROWS)
    with pytest.raises(ValueError, match="pinned evidence"):
        replay_weekly_manifest(original, original.sha256, FRI.date(), SERIES, FRI, CUT, changed)
    assert original == build()


def test_same_artifact_cannot_be_replayed_for_different_context():
    a = build()
    for series, cut in (("other-series", CUT), (SERIES, CUT + LATE)):
        with pytest.raises(ValueError, match="pinned evidence"):
            replay_weekly_manifest(a, a.sha256, FRI.date(), series, FRI, cut, ROWS)
    embedded_change = replace(a, sha256="0" * 64)
    with pytest.raises(ValueError, match="pinned evidence"):
        replay_weekly_manifest(embedded_change, a.sha256, FRI.date(), SERIES, FRI, CUT, ROWS)
