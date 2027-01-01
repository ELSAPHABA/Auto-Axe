"""Strict standalone verifier for the S69 synthetic aggregate wire format.

External pins identify exact canonical bytes. Structural/count validation is not
a replay, login, source attestation, or proof that any supplied aggregate is true.
"""

import json
import re
from hashlib import sha256
from typing import NoReturn

MAX_REPORT_BYTES = 4096
MAX_CUTS = 256
MAX_CONDITION_RESULTS = 99  # Graph: <=100 nodes, including >=1 pinned scalar indicator.
_FORMAT = "synthetic-replay-report-v1"
_SCOPE = "SYNTHETIC_CONDITION_REPLAY"
_TRUTH = ("TRUE", "FALSE", "UNKNOWN", "SKIPPED", "UNEVALUATED")
_REPORT_FIELDS = (
    "format_version scope external_order_allowed request_sha256 checkpoint_sha256 "
    "cut_count condition_result_count offered_cut_count missing_offer_cut_count "
    "source_quality_ok_cut_count source_quality_not_ok_cut_count "
    "effective_truth_counts definite_support_count"
)


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _pin(value: object) -> str:
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("invalid synthetic replay report pin")
    return value


def _fields(value: object, names: str) -> dict[str, object]:
    if type(value) is not dict or value.keys() != set(names.split()):
        raise ValueError("unexpected synthetic replay report fields")
    return value


def _count(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid synthetic replay report count")
    return value


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate synthetic replay report field")
        result[key] = value
    return result


def _integer(text: str) -> int:
    if len(text) > 6:
        raise ValueError("oversized synthetic replay integer")
    return int(text)


def _not_number(text: str) -> NoReturn:
    raise ValueError("nonintegral/nonfinite synthetic replay number")


def _decode_canonical(body: bytes, limit: int) -> object:
    if type(body) is not bytes or not 1 <= len(body) <= limit:
        raise ValueError("invalid synthetic replay bytes")
    try:
        value: object = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_int=_integer,
            parse_float=_not_number,
            parse_constant=_not_number,
        )
        if _canonical(value) != body:
            raise ValueError("synthetic replay JSON must be canonical")
    except RecursionError as exc:
        raise ValueError("synthetic replay JSON exceeds structural limit") from exc
    return value


def validate_synthetic_replay_report(body: bytes, report_sha256: str) -> dict[str, object]:
    """Return the strict detached report body after verification against an external pin.

    This is an aggregate shape and byte-identity check only. The S69 original
    source/checkpoint pins are bound as provenance strings, not independently replayed.
    """
    pin = _pin(report_sha256)
    envelope = _fields(_decode_canonical(body, MAX_REPORT_BYTES), "report report_sha256")
    report = _fields(envelope["report"], _REPORT_FIELDS)
    if _pin(envelope["report_sha256"]) != pin or sha256(_canonical(report)).hexdigest() != pin:
        raise ValueError("synthetic replay report differs from external pin")
    if (
        report["format_version"] != _FORMAT
        or report["scope"] != _SCOPE
        or report["external_order_allowed"] is not False
    ):
        raise ValueError("unsupported synthetic replay report scope")
    _pin(report["request_sha256"])
    _pin(report["checkpoint_sha256"])
    cuts = _count(report["cut_count"], 1, MAX_CUTS)
    terminals = _count(report["condition_result_count"], 1, MAX_CONDITION_RESULTS)
    offered = _count(report["offered_cut_count"], 0, cuts)
    missing = _count(report["missing_offer_cut_count"], 0, cuts)
    source_ok = _count(report["source_quality_ok_cut_count"], 0, cuts)
    source_unknown = _count(report["source_quality_not_ok_cut_count"], 0, cuts)
    if offered + missing != cuts or source_ok + source_unknown != cuts:
        raise ValueError("synthetic replay cut partition mismatch")
    # S16 has at least one pinned indicator. No offered observation makes
    # fresh(None) false, so quality-ready cuts are a subset of offered cuts.
    # Stale/mismatching offers may still fail the independent quality check.
    if source_ok > offered:
        raise ValueError("synthetic replay quality cannot exceed offered cuts")
    cells = cuts * terminals
    truth = _fields(report["effective_truth_counts"], " ".join(_TRUTH))
    counts = {label: _count(truth[label], 0, cells) for label in _TRUTH}
    support = _count(report["definite_support_count"], 0, cells)
    if sum(counts.values()) != cells or counts["TRUE"] + counts["FALSE"] != support:
        raise ValueError("synthetic replay condition partition mismatch")
    return report
