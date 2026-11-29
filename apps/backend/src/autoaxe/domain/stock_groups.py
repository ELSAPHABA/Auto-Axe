"""Versioned group definitions and deterministic, point-in-time group math.

Phase 3 fixture boundary: no network or market credentials, no invented prices.
"""

from datetime import datetime
from decimal import Decimal, localcontext
from statistics import median
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StringConstraints,
    WithJsonSchema,
    model_validator,
)

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import decimal_string, utc_datetime, utc_string

Id = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")]
Version = Annotated[int, Field(strict=True, ge=1, le=9007199254740991)]
Number = Annotated[
    str,
    BeforeValidator(decimal_string),
    WithJsonSchema({"type": "string", "pattern": r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?$"}),
]
Time = Annotated[
    datetime,
    AfterValidator(utc_datetime),
    PlainSerializer(utc_string, return_type=str, when_used="json"),
]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Member(Model):
    instrument_id: Id
    exchange: Literal["XNYS", "XNAS"]
    currency: Literal["USD"] = "USD"
    instrument_type: Literal["equity", "etf"] = "equity"
    weight: Number = "1"

    @model_validator(mode="after")
    def check(self) -> "Member":
        if Decimal(self.weight) < 0 or Decimal(self.weight) > Decimal("1e12"):
            raise ValueError("weight outside supported range")
        if not self.instrument_id.endswith(":" + self.instrument_type):
            raise ValueError("instrument type mismatch")
        return self


class StockGroup(Model):
    schema_version: Literal[1] = 1
    group_id: Id
    version: Version
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    description: Annotated[str, StringConstraints(max_length=2000)] = ""
    tags: Annotated[tuple[Id, ...], Field(max_length=20)] = ()
    weighting_method: Literal["equal", "fixed"] = "equal"
    members: Annotated[tuple[Member, ...], Field(min_length=1, max_length=100)]

    @model_validator(mode="after")
    def check(self) -> "StockGroup":
        if len({m.instrument_id for m in self.members}) != len(self.members):
            raise ValueError("duplicate member")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("duplicate tag")
        if self.weighting_method == "equal" and any(m.weight != "1" for m in self.members):
            raise ValueError("equal weight members require weight 1")
        if sum(Decimal(m.weight) for m in self.members) <= 0:
            raise ValueError("positive weight sum required")
        return self

    def checksum(self) -> str:
        return canonical_sha256(self.model_dump(mode="json"))


class PriceSample(Model):
    instrument_id: Id
    observation_id: Id
    baseline_id: Id
    price: Number
    baseline: Number
    source_event_at: Time
    available_at: Time
    baseline_at: Time
    baseline_available_at: Time
    session_id: Id
    adjustment: Literal["unadjusted", "split_adjusted"]
    quality: Literal["fixture", "missing", "stale", "halted", "unapproved"]

    @model_validator(mode="after")
    def check(self) -> "PriceSample":
        if (
            self.source_event_at > self.available_at
            or self.baseline_at > self.baseline_available_at
        ):
            raise ValueError("availability precedes source time")
        if self.baseline_at > self.source_event_at:
            raise ValueError("baseline after observation")
        if any(
            not Decimal("1e-12") <= Decimal(v) <= Decimal("1e12")
            for v in (self.price, self.baseline)
        ):
            raise ValueError("positive bounded prices required")
        return self


class GroupPolicy(Model):
    as_of: Time
    reference_at: Time
    session_id: Id
    adjustment: Literal["unadjusted", "split_adjusted"] = "unadjusted"
    max_age_seconds: Annotated[int, Field(strict=True, ge=1, le=86400)] = 60
    max_skew_seconds: Annotated[int, Field(strict=True, ge=0, le=86400)] = 5
    partial: bool = False
    min_count: Annotated[int, Field(strict=True, ge=1, le=100)] = 1
    min_coverage: Number = "100"
    min_weight_coverage: Number = "100"
    epsilon: Number = "0"
    threshold: Number = "0"
    threshold_operator: Literal["GTE", "LTE"] = "GTE"

    @model_validator(mode="after")
    def check(self) -> "GroupPolicy":
        if self.reference_at > self.as_of:
            raise ValueError("future baseline")
        if any(not 0 <= Decimal(v) <= 100 for v in (self.min_coverage, self.min_weight_coverage)):
            raise ValueError("coverage range")
        if not 0 <= Decimal(self.epsilon) <= 100:
            raise ValueError("epsilon range")
        return self

    def checksum(self) -> str:
        return canonical_sha256(self.model_dump(mode="json", exclude={"as_of"}))


class GroupSnapshot(Model):
    group_id: Id
    version: Version
    group_checksum: str
    policy_checksum: str
    policy: GroupPolicy
    quality: Literal["fixture", "UNKNOWN"]
    reason: str | None
    valid_count: int
    total_count: int
    coverage: Number
    weight_coverage: Number
    excluded: dict[str, str]
    input_refs: dict[str, tuple[str, str]]
    returns: dict[str, Number]
    metrics: dict[str, Number | None]


METRICS = (
    "GROUP_AVG_RETURN",
    "GROUP_WEIGHTED_RETURN",
    "GROUP_MEDIAN_RETURN",
    "GROUP_UP_COUNT",
    "GROUP_DOWN_COUNT",
    "GROUP_FLAT_COUNT",
    "GROUP_UP_PCT",
    "GROUP_DOWN_PCT",
    "GROUP_FLAT_PCT",
    "GROUP_AVG_UP_RETURN",
    "GROUP_AVG_DOWN_RETURN",
    "GROUP_UP_DOWN_RATIO",
    "GROUP_NET_BREADTH",
    "GROUP_MAX_RETURN",
    "GROUP_MIN_RETURN",
    "GROUP_RETURN_DISPERSION",
    "GROUP_THRESHOLD_COUNT",
    "GROUP_THRESHOLD_PCT",
    "GROUP_RETURN_SPEED",
    "GROUP_RELATIVE_RETURN",
    "GROUP_COVERAGE",
)


def aggregate(
    group: StockGroup,
    policy: GroupPolicy,
    samples: tuple[PriceSample, ...],
    *,
    previous: GroupSnapshot | None = None,
    benchmark_return: str | None = None,
) -> GroupSnapshot:
    """Only comparable, available fixture observations; UNKNOWN never becomes zero."""
    by_id = {s.instrument_id: s for s in samples}
    member_ids = {m.instrument_id for m in group.members}
    if len(by_id) != len(samples) or not set(by_id) <= member_ids:
        raise ValueError("duplicate or unexpected sample")
    excluded: dict[str, str] = {}
    valid: dict[str, PriceSample] = {}
    for member in group.members:
        sample = by_id.get(member.instrument_id)
        if sample is None:
            excluded[member.instrument_id] = "missing"
        elif sample.quality != "fixture":
            excluded[member.instrument_id] = sample.quality
        elif max(sample.available_at, sample.baseline_available_at) > policy.as_of:
            excluded[member.instrument_id] = "not_available"
        elif sample.session_id != policy.session_id or sample.adjustment != policy.adjustment:
            excluded[member.instrument_id] = "incomparable_session_or_adjustment"
        elif sample.baseline_at != policy.reference_at:
            excluded[member.instrument_id] = "baseline_mismatch"
        elif (policy.as_of - sample.source_event_at).total_seconds() > policy.max_age_seconds:
            excluded[member.instrument_id] = "stale"
        else:
            valid[member.instrument_id] = sample
    with localcontext() as ctx:
        ctx.prec = 28
        n, total = len(valid), len(group.members)
        weights = {m.instrument_id: Decimal(m.weight) for m in group.members}
        weight = sum((weights[i] for i in valid), Decimal(0))
        coverage = Decimal(n) * 100 / total
        weighted_coverage = weight * 100 / sum(weights.values())
        values = {i: (Decimal(s.price) / Decimal(s.baseline) - 1) * 100 for i, s in valid.items()}
        refs = {i: (s.observation_id, s.baseline_id) for i, s in valid.items()}
        metrics: dict[str, str | None] = dict.fromkeys(METRICS)
        metrics["GROUP_COVERAGE"] = decimal_string(coverage)
        reason = None
        if not n or not weight:
            reason = "no_valid_weight"
        elif not policy.partial and n != total:
            reason = "strict_coverage"
        elif (
            n < policy.min_count
            or coverage < Decimal(policy.min_coverage)
            or weighted_coverage < Decimal(policy.min_weight_coverage)
        ):
            reason = "insufficient_coverage"
        elif (
            max(s.source_event_at for s in valid.values())
            - min(s.source_event_at for s in valid.values())
        ).total_seconds() > policy.max_skew_seconds:
            reason = "observation_skew"
        if reason is None:
            r = list(values.values())
            avg = sum(r, Decimal(0)) / n
            eps = Decimal(policy.epsilon)
            up = [v for v in r if v > eps]
            down = [v for v in r if v < -eps]
            flat = n - len(up) - len(down)
            threshold = Decimal(policy.threshold)
            hits = sum(
                v >= threshold if policy.threshold_operator == "GTE" else v <= threshold for v in r
            )
            calculated: dict[str, Decimal | int | None] = {
                "GROUP_AVG_RETURN": avg,
                "GROUP_WEIGHTED_RETURN": sum(weights[i] * v for i, v in values.items()) / weight,
                "GROUP_MEDIAN_RETURN": median(r),
                "GROUP_UP_COUNT": len(up),
                "GROUP_DOWN_COUNT": len(down),
                "GROUP_FLAT_COUNT": flat,
                "GROUP_UP_PCT": Decimal(len(up)) * 100 / n,
                "GROUP_DOWN_PCT": Decimal(len(down)) * 100 / n,
                "GROUP_FLAT_PCT": Decimal(flat) * 100 / n,
                "GROUP_AVG_UP_RETURN": sum(up, Decimal(0)) / len(up) if up else None,
                "GROUP_AVG_DOWN_RETURN": sum(down, Decimal(0)) / len(down) if down else None,
                "GROUP_UP_DOWN_RATIO": Decimal(len(up)) / len(down) if down else None,
                "GROUP_NET_BREADTH": Decimal(len(up) - len(down)) * 100 / n,
                "GROUP_MAX_RETURN": max(r),
                "GROUP_MIN_RETURN": min(r),
                "GROUP_RETURN_DISPERSION": (
                    sum(((v - avg) ** 2 for v in r), Decimal(0)) / n
                ).sqrt(),
                "GROUP_THRESHOLD_COUNT": hits,
                "GROUP_THRESHOLD_PCT": Decimal(hits) * 100 / n,
            }
            if benchmark_return is not None:
                calculated["GROUP_RELATIVE_RETURN"] = avg - Decimal(
                    decimal_string(benchmark_return)
                )
            if (
                previous is not None
                and previous.quality == "fixture"
                and previous.group_checksum == group.checksum()
                and previous.policy.model_dump(exclude={"as_of"})
                == policy.model_dump(exclude={"as_of"})
                and set(previous.returns) == set(values)
                and previous.policy.as_of < policy.as_of
            ):
                old = previous.metrics.get("GROUP_AVG_RETURN")
                if old is not None:
                    elapsed = (
                        Decimal(str((policy.as_of - previous.policy.as_of).total_seconds())) / 60
                    )
                    calculated["GROUP_RETURN_SPEED"] = (avg - Decimal(old)) / elapsed
            metrics.update(
                {
                    k: decimal_string(Decimal(v)) if v is not None else None
                    for k, v in calculated.items()
                }
            )
        return GroupSnapshot(
            group_id=group.group_id,
            version=group.version,
            group_checksum=group.checksum(),
            policy_checksum=policy.checksum(),
            policy=policy,
            quality="UNKNOWN" if reason else "fixture",
            reason=reason,
            valid_count=n,
            total_count=total,
            coverage=decimal_string(coverage),
            weight_coverage=decimal_string(weighted_coverage),
            excluded=excluded,
            input_refs=refs,
            returns={i: decimal_string(v) for i, v in values.items()},
            metrics=metrics,
        )
