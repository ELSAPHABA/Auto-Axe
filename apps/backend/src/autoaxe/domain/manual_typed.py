"""Reviewed manual reference records, never official actuals or trading signals."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from autoaxe.domain.calendars import FAMILIES
from autoaxe.domain.expiry_evidence import HOSTS, SOURCES
from autoaxe.domain.types import decimal_string, utc_datetime

TYPED_MANUAL = frozenset(
    {
        "EARNINGS_CONSENSUS",
        "EARNINGS_GUIDANCE_EXCEPTION",
        "US_EQUITY_WITCHING_VERIFY",
        "EXPIRATION_EXCEPTION",
        "ECONOMIC_FORECAST",
    }
)
TYPED_MANUAL_SOURCES = frozenset("manual:" + sid for sid in TYPED_MANUAL)
Text = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=256)
]
Number = Annotated[str, BeforeValidator(decimal_string)]
FiscalYear = Annotated[int, Field(strict=True, ge=1900, le=2200)]


def iso_day(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("ISO date required")
    return value


def iso_time(value: str) -> str:
    return utc_datetime(datetime.fromisoformat(value)).isoformat().replace("+00:00", "Z")


def evidence_url(value: str) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("HTTPS evidence document URL required")
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.port is not None
        or not url.path
        or url.path == "/"
        or any(c.isspace() or ord(c) < 32 for c in value)
    ):
        raise ValueError("HTTPS evidence document URL required")
    return value


Day = Annotated[str, AfterValidator(iso_day)]
Stamp = Annotated[str, AfterValidator(iso_time)]
EvidenceURL = Annotated[str, StringConstraints(max_length=2048), AfterValidator(evidence_url)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    record_key: Text


class Consensus(Record):
    kind: Literal["EARNINGS_CONSENSUS"]
    ticker: Text
    fiscal_year: FiscalYear
    fiscal_quarter: Literal["Q1", "Q2", "Q3", "Q4", "FY"]
    forecast_eps: Number | None
    forecast_revenue: Number | None
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
    analyst_count: Annotated[int, Field(strict=True, ge=1, le=100000)] | None
    survey_date: Day

    @model_validator(mode="after")
    def values(self) -> "Consensus":
        if self.forecast_eps is None and self.forecast_revenue is None:
            raise ValueError("at least one forecast required")
        if self.forecast_revenue is not None and Decimal(self.forecast_revenue) < 0:
            raise ValueError("negative revenue")
        return self


class GuidanceException(Record):
    kind: Literal["EARNINGS_GUIDANCE_EXCEPTION"]
    ticker: Text
    fiscal_year: FiscalYear
    fiscal_quarter: Literal["Q1", "Q2", "Q3", "Q4", "FY"]
    metric: Text
    accounting: Literal["GAAP", "ADJUSTED", "UNKNOWN"]
    low: Number | None
    high: Number | None
    unit: Text
    published_at: Stamp | None
    published_date: Day | None
    review_reason: Text

    @model_validator(mode="after")
    def values(self) -> "GuidanceException":
        if self.low is None and self.high is None:
            raise ValueError("guidance range required")
        if (
            self.low is not None
            and self.high is not None
            and Decimal(self.low) > Decimal(self.high)
        ):
            raise ValueError("reversed guidance range")
        return self


class FamilyProof(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    state: Literal["YES", "NO", "UNKNOWN"]
    source_id: Literal["occ", "cme", "cboe_expiry"]
    source_url: EvidenceURL
    evidence_ref: Text
    contract_ref: Text | None
    family_coverage: Annotated[bool, Field(strict=True)]

    @model_validator(mode="after")
    def evidence(self) -> "FamilyProof":
        if urlsplit(self.source_url).hostname not in HOSTS[self.source_id]:
            raise ValueError("wrong official evidence host")
        if self.state == "YES" and self.contract_ref is None:
            raise ValueError("active contract required")
        if self.state != "YES" and self.contract_ref is not None:
            raise ValueError("unconfirmed contract")
        if self.source_id == "cboe_expiry" and self.family_coverage:
            raise ValueError("product evidence cannot establish family coverage")
        if self.state == "NO" and (not self.family_coverage or self.source_id == "cboe_expiry"):
            raise ValueError("absence requires explicit family-wide evidence")
        return self


class WitchingVerification(Record):
    kind: Literal["US_EQUITY_WITCHING_VERIFY"]
    session_date_et: Day
    families: dict[str, FamilyProof]

    @model_validator(mode="after")
    def evidence(self) -> "WitchingVerification":
        if set(self.families) != set(FAMILIES) or any(
            p.source_id not in SOURCES[k] for k, p in self.families.items()
        ):
            raise ValueError("four source-scoped family proofs required")
        return self


class ExpirationException(Record):
    kind: Literal["EXPIRATION_EXCEPTION"]
    product: Text
    venue: Text
    nominal_expiry_date: Day
    last_trade_date: Day | None
    last_trade_at: Stamp | None
    processing_date: Day | None
    processing_at: Stamp | None
    settlement_date: Day | None
    settlement_at: Stamp | None
    reason: Text

    @model_validator(mode="after")
    def dates(self) -> "ExpirationException":
        from zoneinfo import ZoneInfo

        for day, stamp in (
            (self.last_trade_date, self.last_trade_at),
            (self.processing_date, self.processing_at),
            (self.settlement_date, self.settlement_at),
        ):
            if (
                day
                and stamp
                and datetime.fromisoformat(stamp)
                .astimezone(ZoneInfo("America/New_York"))
                .date()
                .isoformat()
                != day
            ):
                raise ValueError("ET date/timestamp mismatch")
        if not any(
            (
                self.last_trade_date,
                self.last_trade_at,
                self.processing_date,
                self.processing_at,
                self.settlement_date,
                self.settlement_at,
            )
        ):
            raise ValueError("explicit exception date/time required")
        return self


class EconomicForecast(Record):
    kind: Literal["ECONOMIC_FORECAST"]
    indicator: Text
    reference_period: Text
    forecast: Number
    unit: Text
    survey_at: Stamp | None
    survey_date: Day


ManualDetails = Annotated[
    Consensus | GuidanceException | WitchingVerification | ExpirationException | EconomicForecast,
    Field(discriminator="kind"),
]
DETAILS = TypeAdapter(ManualDetails)


def validate_details(
    series_id: str, payload: object, source_url: str, received_at: datetime
) -> ManualDetails:
    result = DETAILS.validate_python(payload)
    if result.kind != series_id:
        raise ValueError("manual kind/series mismatch")
    evidence_url(source_url)
    received_at = utc_datetime(received_at)
    if (
        isinstance(result, (Consensus, EconomicForecast))
        and date.fromisoformat(result.survey_date) > received_at.date()
    ):
        raise ValueError("future survey date")
    if (
        isinstance(result, EconomicForecast)
        and result.survey_at
        and datetime.fromisoformat(result.survey_at) > received_at
    ):
        raise ValueError("future survey time")
    if isinstance(result, GuidanceException):
        if result.published_at and datetime.fromisoformat(result.published_at) > received_at:
            raise ValueError("future publication")
        if result.published_date and date.fromisoformat(result.published_date) > received_at.date():
            raise ValueError("future publication date")
    if isinstance(result, (WitchingVerification, ExpirationException)) and urlsplit(
        source_url
    ).hostname not in set().union(*HOSTS.values()):
        raise ValueError("official expiry evidence URL required")
    return result
