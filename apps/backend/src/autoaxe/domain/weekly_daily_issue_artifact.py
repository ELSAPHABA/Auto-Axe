"""Portable, checksummed synthetic forecasts for matched scoring without a training tape.

The external checksum identifies exact bytes; it is not source authentication. The
compact receipt records the issued votes, not the omitted candidates or a proof of fit.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from functools import cache
from hashlib import sha256
from typing import NoReturn, cast, get_args

from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.weekly_baseline import BaselineWindow
from autoaxe.domain.weekly_daily_comparison import (
    WeeklyDailyComparisonIssue,
    WeeklyDailyComparisonScore,
    _checked_join,
    _cut,
    _Forecast,
    _score_frozen,
    _ScoreInput,
)
from autoaxe.domain.weekly_daily_feature_fold import Basis
from autoaxe.domain.weekly_daily_knn import KNN_VERSION, DailyKNNNeighbor, DailyKNNPrediction
from autoaxe.domain.weekly_daily_scaler import MAX_RATIONAL_BITS, SCALER_VERSION
from autoaxe.domain.weekly_dataset import MAX_DATASET_ANCHORS, _json
from autoaxe.domain.weekly_fold import WeeklyAnchor
from autoaxe.domain.weekly_manifest import POLICY_VERSION, _fix
from autoaxe.domain.weekly_research import PriceFix, Target
from autoaxe.domain.workflow_calendar import XNYS_VERSION, bounds

SCHEMA_VERSION = "weekly-daily-issue-v1"
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
_MAX_ID_BYTES = 4096
_MAX_REVISION = 2**53 - 1
_PINS = {
    "schema": SCHEMA_VERSION,
    "scope": "synthetic-development",
    "calendar_version": XNYS_VERSION,
    "policy_version": POLICY_VERSION,
    "scaler_version": SCALER_VERSION,
    "knn_version": KNN_VERSION,
}
_LOCAL = ("validation_numeric_limit", "distance_numeric_limit")
_GLOBAL = ("training_numeric_limit", "insufficient_training_rows")


@dataclass(frozen=True)
class WeeklyDailyIssueArtifact:
    payload: bytes
    sha256: str


def _count(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid portable issue integer")
    return value


def _text(value: object) -> str:
    if (
        type(value) is not str
        or not 1 <= len(value) <= _MAX_ID_BYTES
        or len(value.encode("utf-8")) > _MAX_ID_BYTES
        or not value.strip()
    ):
        raise ValueError("invalid portable issue identifier")
    return value


def _series(value: object) -> str:
    text = _text(value)
    if len(text) > 256:
        raise ValueError("portable issue series exceeds 256 characters")
    return text


def _fields(value: object, names: str) -> dict[str, object]:
    if type(value) is not dict or value.keys() != set(names.split()):
        raise ValueError("unexpected portable issue fields")
    return value


def _ids(value: object, n: int) -> tuple[str, ...]:
    if not isinstance(value, tuple | list) or type(value) not in (tuple, list) or len(value) != n:
        raise ValueError("invalid portable issue references")
    return tuple(_text(v) for v in value)


def _instant(value: object) -> datetime:
    if type(value) is not str or len(value) > 27 or not value.endswith("Z"):
        raise ValueError("expected canonical issue UTC timestamp")
    instant = datetime.fromisoformat(value)
    if utc_string(instant) != value:
        raise ValueError("noncanonical issue UTC timestamp")
    return instant


def _anchor(obj: dict[str, object]) -> WeeklyAnchor:
    day = obj["friday"]
    if type(day) is not str or len(day) != 10:
        raise ValueError("invalid portable issue Friday")
    friday = date.fromisoformat(day)
    if friday.isoformat() != day:
        raise ValueError("noncanonical portable issue Friday")
    return WeeklyAnchor(friday, _instant(obj["cutoff"]))


def _calendar(day: date) -> tuple[datetime, datetime, datetime]:
    # Same reviewed calendar scope and full-week admission as S54. A dropped
    # row needs only an actual NY Friday identity; its evidence may be absent.
    if not 2024 <= day.year <= 2028:
        raise ValueError("admitted issue Friday outside reviewed calendar")
    if (day - timedelta(days=11)).year < 2024 or (day + timedelta(days=3)).year > 2028:
        raise ValueError("admitted issue spans unreviewed calendar dates")
    week = tuple(bounds(day - timedelta(days=i), XNYS_VERSION) for i in range(4, -1, -1))
    fri = week[-1]
    mon = bounds(day + timedelta(days=3), XNYS_VERSION)
    if (
        fri is None
        or mon is None
        or None in week
        or not any(bounds(day - timedelta(days=i), XNYS_VERSION) for i in range(7, 12))
    ):
        raise ValueError("admitted issue anchor lacks a full reviewed week")
    return fri[1], mon[0], mon[1]


def _price(value: object) -> Decimal:
    # An S03 compact native Decimal can expand beyond 128 fixed-point characters.
    if (
        type(value) is not str
        or len(value) > 258
        or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]*[1-9])?", value)
    ):
        raise ValueError("invalid canonical Friday price")
    price = Decimal(value)
    if price <= 0 or abs(price.adjusted()) > 128:
        raise ValueError("Friday price outside portable range")
    if len(str(price)) > 128:
        # A large integer such as 1E+128 can have a shorter equivalent S03
        # input. Trim only exact coefficient zeros, never context-normalize.
        sign, digits, exp = price.as_tuple()
        assert isinstance(exp, int)
        keep = len(digits)
        while keep > 1 and digits[keep - 1] == 0:
            keep -= 1
        short = Decimal((sign, digits[:keep], exp + len(digits) - keep))
        if decimal_string(short) != value:
            raise ValueError("Friday price outside S03 representable range")
    return price


def _friday_fix(
    value: object, series: str, basis: tuple[str, ...] | None, close: datetime, cut: datetime
) -> PriceFix:
    obj = _fields(
        value,
        "series_id ref revision event_at available_at ingested_at price "
        "currency adjustment generation final",
    )
    fix_basis = tuple(_text(obj[k]) for k in ("series_id", "currency", "adjustment", "generation"))
    if fix_basis != basis or fix_basis[0] != series or obj["final"] is not True:
        raise ValueError("frozen portable Friday basis or final flag differs")
    event, available, ingested = (
        _instant(obj[k]) for k in ("event_at", "available_at", "ingested_at")
    )
    if event != close or max(available, ingested) > cut:
        raise ValueError("frozen Friday fix is not at the reviewed close and known by its cutoff")
    # Native PriceFix additionally enforces event <= both receipt times.
    return PriceFix(
        series,
        _text(obj["ref"]),
        _count(obj["revision"], 1, _MAX_REVISION),
        event,
        available,
        ingested,
        _price(obj["price"]),
        fix_basis[1],
        fix_basis[2],
        fix_basis[3],
        True,
    )


def _distance(value: object) -> Fraction:
    if type(value) is not list or len(value) != 2:
        raise ValueError("expected a hexadecimal issue distance pair")
    parts: list[int] = []
    for v in value:
        if (
            type(v) is not str
            or not 1 <= len(v) <= MAX_RATIONAL_BITS // 4
            or not re.fullmatch(r"(?:0|[1-9a-f][0-9a-f]*)", v)
        ):
            raise ValueError("invalid hexadecimal issue distance")
        parts.append(int(v, 16))
    a, b = parts
    if not b:
        raise ValueError("zero denominator in issue distance")
    q = Fraction(a, b)
    if (q.numerator, q.denominator) != (a, b):
        raise ValueError("issue distance must be reduced")
    return q


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate portable issue JSON key")
    return obj


def _json_int(text: str) -> int:
    if len(text) > 16:
        raise ValueError("oversized portable issue JSON integer")
    return int(text)


def _not_number(text: str) -> NoReturn:
    raise ValueError("floating-point or nonfinite JSON numbers are not portable issue fields")


def _decode(payload: bytes) -> tuple[Basis | None, _ScoreInput]:
    try:
        data: object = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_int=_json_int,
            parse_float=_not_number,
            parse_constant=_not_number,
        )
        return _validate(data, payload)
    except (RecursionError, OverflowError) as exc:
        raise ValueError("portable issue exceeds supported structural or timestamp limits") from exc


def _validate(data: object, payload: bytes) -> tuple[Basis | None, _ScoreInput]:
    obj = _fields(
        data,
        "schema scope calendar_version policy_version scaler_version knn_version k "
        "series_id target fit_at validation_end holdout_start basis train_count up_count rows",
    )
    if any(obj[k] != v for k, v in _PINS.items()) or _count(obj["k"], 3, 3) != 3:
        raise ValueError("unsupported portable issue version or scope")
    series = _series(obj["series_id"])
    if type(obj["target"]) is not str or obj["target"] not in get_args(Target):
        raise ValueError("invalid portable issue target")
    target = cast(Target, obj["target"])
    w = BaselineWindow(_instant(obj["fit_at"]), _instant(obj["validation_end"]))
    holdout = _instant(obj["holdout_start"])
    n = _count(obj["train_count"], 0, MAX_DATASET_ANCHORS)
    up = _count(obj["up_count"], 0, n)
    raw = obj["rows"]
    basis = None if obj["basis"] is None else cast(Basis, _ids(obj["basis"], 4))
    if (
        type(raw) is not list
        or n + len(raw) > MAX_DATASET_ANCHORS
        or w.validation_end > holdout
        or (basis is not None and basis[0] != series)
    ):
        raise ValueError("invalid portable issue scope or cohort bounds")

    # Cache only within this bounded artifact, never persist IDs or candidate state.
    calendar = cache(_calendar)
    origins: dict[date, tuple[WeeklyAnchor, tuple[str, ...], tuple[str, ...], datetime, bool]] = {}
    forecasts: list[_Forecast] = []
    reasons: set[str | None] = set()
    for item in raw:
        row = _fields(item, "friday cutoff status reason feature_refs friday_fix neighbors")
        a = _anchor(row)
        if not w.fit_at <= a.cutoff < w.validation_end or (
            forecasts and a.friday <= forecasts[-1].anchor.friday
        ):
            raise ValueError("portable validation anchors not unique, sorted and in-window")
        status, reason, neighbors = row["status"], row["reason"], row["neighbors"]
        if type(neighbors) is not list:
            raise ValueError("invalid portable issue neighbor list")
        if status == "FEATURE_DROPPED":
            if (
                reason != "incomplete_features"
                or row["friday_fix"] is not None
                or row["feature_refs"] != []
                or neighbors
            ):
                raise ValueError("dropped portable row discloses features or votes")
            forecasts.append(_Forecast(a, None, None, "incomplete_features"))
            continue
        close = calendar(a.friday)[0]
        refs = _ids(row["feature_refs"], 6)
        fix = _friday_fix(row["friday_fix"], series, basis, close, a.cutoff)
        if refs[-1] != fix.ref:
            raise ValueError("portable Friday source does not match the six references")
        if status == "ABSTAINED":
            if type(reason) is not str or reason not in (*_LOCAL, *_GLOBAL) or neighbors:
                raise ValueError("invalid portable abstention")
            if (
                (n == 0 and reason != "insufficient_training_rows")
                or (n < 3 and reason not in _GLOBAL)
                or (n >= 3 and reason == "insufficient_training_rows")
            ):
                raise ValueError("portable abstention contradicts training support")
            reasons.add(reason)
            forecasts.append(_Forecast(a, fix, None, reason))
            continue
        if status != "ISSUED" or reason is not None or n < 3 or len(neighbors) != 3:
            raise ValueError("invalid portable issued vote")
        reasons.add(None)
        keys: list[tuple[Fraction, datetime, tuple[str, ...]]] = []
        voters: set[date] = set()
        votes = 0
        for candidate in neighbors:
            nn = _fields(
                candidate, "friday cutoff feature_refs label_refs known_at up distance_squared"
            )
            t = _anchor(nn)
            friday_close, monday_open, monday_close = calendar(t.friday)
            frefs = _ids(nn["feature_refs"], 6)
            lrefs = _ids(nn["label_refs"], 2)
            known, positive = _instant(nn["known_at"]), nn["up"]
            if (
                not friday_close <= t.cutoff < w.fit_at
                or t.friday in voters
                or type(positive) is not bool
                or not (monday_open if target == "MONDAY_GAP" else monday_close) <= known < w.fit_at
                or (target != "MONDAY_INTRADAY" and lrefs[0] != frefs[-1])
            ):
                raise ValueError("invalid portable training vote origin or target receipts")
            voters.add(t.friday)
            origin = (t, frefs, lrefs, known, positive)
            if origins.setdefault(t.friday, origin) != origin:
                raise ValueError("inconsistent repeated portable training origin")
            votes += positive
            keys.append((_distance(nn["distance_squared"]), t.cutoff, frefs))
        if keys != sorted(keys):
            raise ValueError("unordered portable nearest-neighbor receipts")
        forecasts.append(_Forecast(a, fix, Fraction(votes, 3), None))
    positive_seen = sum(origin[-1] for origin in origins.values())
    if (
        (basis is not None) != bool(n or reasons)
        or ("training_numeric_limit" in reasons and len(reasons) != 1)
        or positive_seen > up
        or len(origins) - positive_seen > n - up
        or any(f.anchor.friday in origins for f in forecasts)
    ):
        raise ValueError("portable issue cohort contradicts its training summary")
    if _json(obj) != payload:
        raise ValueError("portable issue bytes are not canonical JSON")
    return basis, _ScoreInput(
        series, target, w, holdout, Fraction(up, n) if n else None, tuple(forecasts)
    )


def _neighbor(n: DailyKNNNeighbor) -> dict[str, object]:
    # S59 checked native, nonnegative and <=32768 bits per reduced component.
    distance = n.distance_squared
    return {
        "friday": n.anchor.friday.isoformat(),
        "cutoff": utc_string(n.anchor.cutoff),
        "feature_refs": _ids(n.feature_refs, 6),
        "label_refs": _ids(n.label_refs, 2),
        "known_at": utc_string(n.known_at),
        "up": n.up,
        "distance_squared": [format(distance.numerator, "x"), format(distance.denominator, "x")],
    }


def _wire_row(a: WeeklyAnchor, p: DailyKNNPrediction | None) -> dict[str, object]:
    refs: tuple[str, ...] = ()
    friday = None
    neighbors: list[dict[str, object]] = []
    status = "FEATURE_DROPPED"
    reason: str | None = "incomplete_features"
    if p is not None:
        status, reason = ("ISSUED", None) if p.reason is None else ("ABSTAINED", p.reason)
        refs = _ids(tuple(f.ref for f in p.feature_fixes), 6)
        fix = p.feature_fixes[-1]
        _count(fix.revision, 1, _MAX_REVISION)
        for text in (fix.series_id, fix.currency, fix.adjustment, fix.generation):
            _text(text)
        friday = _fix(fix)
        neighbors = [_neighbor(n) for n in p.neighbors]
    return {
        "friday": a.friday.isoformat(),
        "cutoff": utc_string(a.cutoff),
        "status": status,
        "reason": reason,
        "feature_refs": refs,
        "friday_fix": friday,
        "neighbors": neighbors,
    }


def freeze_weekly_daily_issue(*, issue: WeeklyDailyComparisonIssue) -> WeeklyDailyIssueArtifact:
    """Export validated S59 issuance, not validation results or the raw fold."""
    joined = _checked_join(issue)
    fold = issue.knn.scaling.fold
    wire: list[dict[str, object]] = []
    obj: dict[str, object] = {
        **_PINS,
        "k": 3,
        "series_id": _series(fold.series_id),
        "target": fold.target,
        "fit_at": utc_string(fold.window.fit_at),
        "validation_end": utc_string(fold.window.validation_end),
        "holdout_start": utc_string(fold.holdout_start),
        "basis": _ids(fold.basis, 4) if fold.basis is not None else None,
        "train_count": issue.train_count,
        "up_count": issue.up_count,
        "rows": wire,
    }
    size = len(_json(obj))
    for a, prediction in joined:
        row = _wire_row(a, prediction)
        size += len(_json(row)) + bool(wire)
        if size > MAX_ARTIFACT_BYTES:
            raise ValueError("portable issue exceeds maximum size")
        wire.append(row)
    payload = _json(obj)
    _decode(payload)  # Never export an internally inconsistent or unimportable receipt.
    return WeeklyDailyIssueArtifact(payload, sha256(payload).hexdigest())


def _verify_pinned(payload: bytes, trusted_sha256: str) -> tuple[Basis | None, _ScoreInput]:
    """Verify once and preserve the basis, even for a trained fold with no validation rows."""
    if (
        type(payload) is not bytes
        or not 1 <= len(payload) <= MAX_ARTIFACT_BYTES
        or type(trusted_sha256) is not str
        or not re.fullmatch(r"[0-9a-f]{64}", trusted_sha256)
        or sha256(payload).hexdigest() != trusted_sha256
    ):
        raise ValueError("portable issue differs from separately pinned bounded bytes")
    return _decode(payload)


def score_weekly_daily_issue_artifact(
    *, payload: bytes, trusted_sha256: str, score_at: datetime, rows: Sequence[PriceFix]
) -> WeeklyDailyComparisonScore:
    """Score separately pinned canonical issue bytes and a bounded later outcome tape."""
    _, frozen = _verify_pinned(payload, trusted_sha256)
    return _score_frozen(frozen, _cut(score_at), rows)
