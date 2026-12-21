"""Canonical UTF-8 evidence for a disclosed synthetic realized report, in memory only."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from hashlib import sha256

from autoaxe.domain.realized_equity import Drawdown, RealizedEquity, RealizedTrade
from autoaxe.domain.realized_payoff import RealizedPayoff
from autoaxe.domain.synthetic_realized_report import summarize_synthetic_realized_report
from autoaxe.domain.synthetic_weekly_sharpe import WeeklySharpe
from autoaxe.domain.types import utc_datetime
from autoaxe.domain.weekly_close_activity import WeeklyCloseActivityReport
from autoaxe.domain.weekly_realized_returns import WeekCoverage, WeeklyRealizedReturn

FORMAT_VERSION = "synthetic-realized-report-v1"


@dataclass(frozen=True)
class SyntheticRealizedArtifact:
    """Versioned UTF-8 bytes and their lowercase SHA-256 checksum, not authentication."""

    canonical_json: bytes
    sha256: str


def _time(value: datetime) -> str:
    return utc_datetime(value).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _number(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if not value.is_finite():
        raise ValueError("synthetic report artifact requires a finite Decimal")
    if value.is_zero():
        return "0"
    adjusted = value.adjusted()
    if -6 <= adjusted < 21:
        fixed = format(value, "f")
        return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed
    # Avoid materializing a potentially wide field of zeros at an extreme exponent.
    digits = "".join(map(str, value.as_tuple().digits)).rstrip("0")
    mantissa = digits[0] + ("." + digits[1:] if len(digits) > 1 else "")
    sign = "-" if value.is_signed() else ""
    return f"{sign}{mantissa}e{adjusted}"


def _week(row: WeeklyRealizedReturn) -> dict[str, object]:
    return {
        "start_at": _time(row.start_at),
        "end_at": _time(row.end_at),
        "complete": row.complete,
        "trade_count": row.trade_count,
        "net": _number(row.net),
        "opening_balance": _number(row.opening_balance),
        "ending_balance": _number(row.ending_balance),
        "return_fraction": _number(row.return_fraction),
    }


def _sharpe(value: WeeklySharpe) -> dict[str, object]:
    return {
        "week_count": value.week_count,
        "weekly_risk_free": _number(value.weekly_risk_free),
        "periods_per_year": value.periods_per_year,
        "status": value.status,
        "mean_excess_return": _number(value.mean_excess_return),
        "sample_variance": _number(value.sample_variance),
        "weekly_sharpe": _number(value.weekly_sharpe),
        "annualized_sharpe": _number(value.annualized_sharpe),
    }


def _activity(value: WeeklyCloseActivityReport) -> dict[str, object]:
    return {
        "weeks": [
            {
                "start_at": _time(row.start_at),
                "end_at": _time(row.end_at),
                "status": row.status,
                "trade_count": row.trade_count,
            }
            for row in value.weeks
        ],
        "active_count": value.active_count,
        "confirmed_idle_count": value.confirmed_idle_count,
        "unknown_count": value.unknown_count,
        "longest_active_run": value.longest_active_run,
        "longest_confirmed_idle_run": value.longest_confirmed_idle_run,
        "longest_unknown_run": value.longest_unknown_run,
    }


def _drawdown(value: Drawdown) -> dict[str, object]:
    return {
        "peak_at": _time(value.peak_at),
        "trough_at": _time(value.trough_at),
        "peak_balance": _number(value.peak_balance),
        "trough_balance": _number(value.trough_balance),
        "amount": _number(value.amount),
        "fraction": _number(value.fraction),
    }


def _equity(value: RealizedEquity | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "points": [
            {"at": _time(point.at), "balance": _number(point.balance)} for point in value.points
        ],
        "max_absolute_drawdown": _drawdown(value.max_absolute_drawdown),
        "max_relative_drawdown": _drawdown(value.max_relative_drawdown),
    }


def _payoff(value: RealizedPayoff | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "win_count": value.win_count,
        "loss_count": value.loss_count,
        "zero_count": value.zero_count,
        "total_gain": _number(value.total_gain),
        "total_loss": _number(value.total_loss),
        "net": _number(value.net),
        "average_win": _number(value.average_win),
        "average_loss": _number(value.average_loss),
        "payoff_ratio": _number(value.payoff_ratio),
    }


def build_synthetic_realized_artifact(
    *,
    start_at: datetime,
    opening_balance: Decimal,
    currency: str,
    coverage: Sequence[WeekCoverage],
    trades: Sequence[RealizedTrade],
    weekly_risk_free: Decimal,
    periods_per_year: int,
) -> SyntheticRealizedArtifact:
    """Project a report built from S25's bounded fixture input, excluding hidden closes.

    Only the explicit v1 fields enter the compact sorted object, including nulls.
    The checksum identifies changes to these disclosed bytes; it does not bind
    undocumented fixture evidence, verify provenance or authenticate anything.
    """
    report = summarize_synthetic_realized_report(
        start_at=start_at,
        opening_balance=opening_balance,
        currency=currency,
        coverage=coverage,
        trades=trades,
        weekly_risk_free=weekly_risk_free,
        periods_per_year=periods_per_year,
    )
    fields = {
        "format_version": FORMAT_VERSION,
        "currency": report.currency,
        "start_at": _time(report.start_at),
        "end_at": _time(report.end_at),
        "opening_balance": _number(report.opening_balance),
        "status": report.status,
        "gaps": [
            {"start_at": _time(row.start_at), "end_at": _time(row.end_at)} for row in report.gaps
        ],
        "trade_log": [
            {"closed_at": _time(row.closed_at), "net": _number(row.net)} for row in report.trade_log
        ],
        "weekly_returns": [_week(row) for row in report.weekly_returns.weeks],
        "weekly_sharpe": _sharpe(report.weekly_sharpe),
        "close_activity": _activity(report.close_activity),
        "equity": _equity(report.equity),
        "payoff": _payoff(report.payoff),
    }
    payload = json.dumps(
        fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return SyntheticRealizedArtifact(canonical_json=payload, sha256=sha256(payload).hexdigest())
