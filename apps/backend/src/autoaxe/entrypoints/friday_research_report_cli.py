"""Emit an offline aggregate synthetic Friday report from a trusted local directory.

No discovery, writes, web requests, database, model re-fit or trading actions.
Input paths are derived only from pinned digests; the trusted directory must not
be modified during a read. A checksum identifies bytes, not source authority.
"""

import argparse
import json
import os
import re
import stat
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from typing import NoReturn, overload

from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.weekly_daily_comparison import (
    DailyComparisonMetrics,
    WeeklyDailyComparisonScore,
)
from autoaxe.domain.weekly_daily_issue_artifact import (
    MAX_ARTIFACT_BYTES,
    _count,
    _fields,
    _instant,
    _json_int,
    _not_number,
    _price,
    _series,
    _text,
    _unique,
)
from autoaxe.domain.weekly_daily_pooled_score import (
    MAX_FOLDS,
    MAX_TOTAL_BYTES,
    PinnedWeeklyDailyIssue,
    WeeklyDailyPooledScore,
    score_pooled_weekly_daily_issues,
)
from autoaxe.domain.weekly_dataset import MAX_DATASET_ROWS, _json
from autoaxe.domain.weekly_research import PriceFix
from autoaxe.domain.workflow_calendar import XNYS_VERSION

MAX_MANIFEST_BYTES = 64 * 1024
MAX_OUTCOMES_BYTES = 8 * 1024 * 1024
_SCOPE = "synthetic-development"
_COUNTERS = (
    "validation_count",
    "not_yet_issued_count",
    "feature_dropped_count",
    "baseline_abstained_count",
    "knn_abstained_count",
    "paired_count",
    "unresolved_count",
    "scored_count",
)


def _pin(value: object) -> str:
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("expected an external lowercase report checksum")
    return value


def _reparse(info: os.stat_result) -> bool:
    return bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _trusted_root(root: Path) -> None:
    if not isinstance(root, Path) or root.anchor.startswith(("\\\\", "//")):
        raise ValueError("trusted local report directory required")
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or _reparse(info):
        raise ValueError("trusted report root must be an ordinary directory")


def _read(path: Path, limit: int) -> bytes:
    # No globbing, directory creation, redirects or following final symlinks.
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or _reparse(info)
        or info.st_nlink > 1
        or not 0 < info.st_size <= limit
    ):
        raise ValueError("expected a single-link bounded regular input file")
    with path.open("rb") as f:
        data = f.read(min(info.st_size, limit) + 1)
    if len(data) != info.st_size:
        raise ValueError("report input changed while reading")
    return data


def _pinned_json(path: Path, digest: str, limit: int) -> object:
    data = _read(path, limit)
    if sha256(data).hexdigest() != digest:
        raise ValueError("pinned report input checksum differs")
    try:
        value: object = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_int=_json_int,
            parse_float=_not_number,
            parse_constant=_not_number,
        )
        if _json(value) != data:
            raise ValueError(
                "report input must be canonical UTF-8 JSON without trailing whitespace"
            )
    except RecursionError as exc:
        raise ValueError("report input exceeds structural limit") from exc
    return value


def _input_manifest(root: Path, digest: str) -> tuple[datetime, tuple[str, ...], str]:
    item = _fields(
        _pinned_json(root / f"friday-report-{digest}.json", digest, MAX_MANIFEST_BYTES),
        "schema scope score_at issue_sha256 outcomes_sha256",
    )
    raw = item["issue_sha256"]
    if (
        item["schema"] != "friday-research-report-input-v1"
        or item["scope"] != _SCOPE
        or type(raw) is not list
        or not 1 <= len(raw) <= MAX_FOLDS
    ):
        raise ValueError("invalid synthetic report input manifest")
    issues = tuple(_pin(v) for v in raw)
    if len(set(issues)) != len(issues):
        raise ValueError("duplicate report issue pin")
    return _instant(item["score_at"]), issues, _pin(item["outcomes_sha256"])


def _outcome_price(value: object) -> Decimal:
    price = _price(value)
    # S03's canonical wire may expand 1E+128 to 129 digits. S59 re-validates
    # selected outcome facts as native S03 *inputs*, so restore a compact
    # equivalent when needed. Do not call context-dependent normalize().
    if len(str(price)) > 128:
        _, digits, exp = price.as_tuple()
        assert isinstance(exp, int)
        keep = len(digits)
        while keep > 1 and digits[keep - 1] == 0:
            keep -= 1
        price = Decimal((0, digits[:keep], exp + len(digits) - keep))
    return price


def _outcomes(root: Path, digest: str) -> tuple[str, tuple[PriceFix, ...]]:
    item = _fields(
        _pinned_json(root / f"weekly-daily-outcomes-{digest}.json", digest, MAX_OUTCOMES_BYTES),
        "schema scope series_id rows",
    )
    raw = item["rows"]
    if (
        item["schema"] != "weekly-daily-synthetic-outcomes-v1"
        or item["scope"] != _SCOPE
        or type(raw) is not list
        or len(raw) > MAX_DATASET_ROWS
    ):
        raise ValueError("invalid synthetic report outcomes")
    series = _series(item["series_id"])
    fixes: list[PriceFix] = []
    for v in raw:
        row = _fields(
            v,
            "series_id ref revision event_at available_at ingested_at price "
            "currency adjustment generation final",
        )
        final = row["final"]
        if row["series_id"] != series or type(final) is not bool:
            raise ValueError("incorrect outcome series or final flag")
        fixes.append(
            PriceFix(
                series,
                _text(row["ref"]),
                _count(row["revision"], 1, 2**53 - 1),
                _instant(row["event_at"]),
                _instant(row["available_at"]),
                _instant(row["ingested_at"]),
                _outcome_price(row["price"]),
                _text(row["currency"]),
                _text(row["adjustment"]),
                _text(row["generation"]),
                final,
            )
        )
    return series, tuple(fixes)


class _OutcomeTape(Sequence[PriceFix]):
    """S61 checks all issue pins, scopes and windows before observing this tape."""

    def __init__(self, root: Path, digest: str) -> None:
        self.root = root
        self.digest = digest

    @cached_property
    def contents(self) -> tuple[str, tuple[PriceFix, ...]]:
        return _outcomes(self.root, self.digest)

    def __len__(self) -> int:
        return len(self.contents[1])

    @overload
    def __getitem__(self, i: int, /) -> PriceFix: ...

    @overload
    def __getitem__(self, i: slice, /) -> tuple[PriceFix, ...]: ...

    def __getitem__(self, i: int | slice, /) -> PriceFix | tuple[PriceFix, ...]:
        return self.contents[1][i]


def _exact(q: Fraction | None) -> str | None:
    return None if q is None else f"{q.numerator}/{q.denominator}"


def _metric(m: DailyComparisonMetrics) -> dict[str, str | None]:
    return {
        "brier_exact": _exact(m.brier_exact),
        "accuracy_exact": _exact(m.accuracy_exact),
        "brier": decimal_string(m.brier) if m.brier is not None else None,
        "accuracy": decimal_string(m.accuracy) if m.accuracy is not None else None,
    }


def _summary(
    result: WeeklyDailyComparisonScore | WeeklyDailyPooledScore, reasons: Counter[str]
) -> dict[str, object]:
    return {
        "counts": {k: getattr(result, k) for k in _COUNTERS},
        "reason_counts": dict(reasons),
        "baseline": _metric(result.baseline),
        "knn": _metric(result.knn),
    }


def _report(result: WeeklyDailyPooledScore) -> bytes:
    folds: list[dict[str, object]] = []
    all_reasons: Counter[str] = Counter()
    for fold in result.fold_scores:
        reasons = Counter(
            row.reason
            for row in fold.rows
            if row.status != "NOT_YET_ISSUED" and row.reason is not None
        )
        all_reasons.update(reasons)
        folds.append(
            {
                "fit_at": utc_string(fold.window.fit_at),
                "validation_end": utc_string(fold.window.validation_end),
                **_summary(fold, reasons),
            }
        )
    return _json(
        {
            "schema": "friday-research-report-v1",
            "scope": _SCOPE,
            "mode": "RESEARCH_EOD",
            "external_order_allowed": False,
            "series_id": result.series_id,
            "target": result.target,
            "calendar_version": XNYS_VERSION,
            "score_at": utc_string(result.score_at),
            "holdout_start": utc_string(result.holdout_start),
            "folds": folds,
            "pooled": _summary(result, all_reasons),
        }
    )


def build_friday_research_report(*, root: Path, manifest_sha256: str) -> bytes:
    """Return canonical aggregate report bytes, without a trailing newline."""
    digest = _pin(manifest_sha256)
    _trusted_root(root)
    cut, issue_pins, outcomes_pin = _input_manifest(root, digest)
    issues: list[PinnedWeeklyDailyIssue] = []
    remaining = MAX_TOTAL_BYTES
    for pin in issue_pins:
        payload = _read(root / f"weekly-daily-issue-{pin}.json", min(remaining, MAX_ARTIFACT_BYTES))
        remaining -= len(payload)
        issues.append(PinnedWeeklyDailyIssue(payload, pin))
    tape = _OutcomeTape(root, outcomes_pin)
    result = score_pooled_weekly_daily_issues(issues=issues, score_at=cut, rows=tape)
    if tape.contents[0] != result.series_id:
        raise ValueError("synthetic outcome tape is not for this report series")
    return _report(result)


class _Arguments(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse's default error message can echo a user path or a raw argument.
        raise ValueError("invalid report arguments")


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Arguments(allow_abbrev=False, description="Print a synthetic research report.")
    parser.add_argument("--root", action="append", type=Path, required=True, metavar="DIR")
    parser.add_argument("--manifest-sha256", action="append", required=True, metavar="HEX")
    try:
        args = parser.parse_args(argv)
        if len(args.root) != 1 or len(args.manifest_sha256) != 1:
            raise ValueError("each report option must be given once")
        body = build_friday_research_report(
            root=args.root[0], manifest_sha256=args.manifest_sha256[0]
        )
    except SystemExit as exc:  # --help
        return 0 if exc.code == 0 else 2
    except (OSError, ValueError, OverflowError):
        print(
            "Invalid synthetic report input: check the directory, manifest pin and file schemas.",
            file=sys.stderr,
        )
        return 2
    sys.stdout.buffer.write(body + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
