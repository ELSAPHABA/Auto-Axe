"""Exact original daily-bar review binding, without storing raw provider payloads."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import decimal_string
from autoaxe.domain.volume import NEW_YORK

OHLCV = ("open", "high", "low", "close", "volume")
BINDING_KEYS = (
    "finality_binding_version",
    "original_bar_sha256",
    "reviewed_bar_sha256",
    "normalized_bar_sha256",
    "finality_grant_ref",
    "original_session_timestamp",
)


def is_digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def decode_original_chart(raw: bytes) -> Any:
    """Reject ambiguous original JSON while preserving exact decimal values."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid(_: str) -> Any:
        raise ValueError("nonfinite chart number")

    return json.loads(
        raw.decode("utf-8"), parse_float=Decimal, object_pairs_hook=pairs, parse_constant=invalid
    )


@dataclass(frozen=True)
class FinalBarReview:
    evidence_ref: str
    original_bar_sha256: str
    adjustment_generation: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.evidence_ref, str)
            or not 1 <= len(self.evidence_ref.strip()) <= 512
            or not is_digest(self.original_bar_sha256)
            or not isinstance(self.adjustment_generation, str)
            or not 1 <= len(self.adjustment_generation.strip()) <= 128
        ):
            raise ValueError("invalid exact bar review")


def original_bar_sha256(
    symbol: str, generation: str, stamp: int, values: tuple[Decimal, ...], adjclose: Decimal
) -> str:
    """Hash exact numeric values (not JSON spelling), epoch seconds and scope."""
    if type(stamp) is not int or len(values) != 5:
        raise ValueError("invalid original daily bar shape")
    return canonical_sha256(
        {
            "version": 2,
            "symbol": symbol,
            "currency": "USD",
            "interval": "1d",
            "adjustment_generation": generation,
            "timestamp": stamp,
            **{key: decimal_string(value) for key, value in zip(OHLCV, values, strict=True)},
            "adjclose": decimal_string(adjclose),
        }
    )


def normalized_bar_sha256(symbol: str, session: str, metadata: dict[str, Any]) -> str:
    """Bind stored normalized OHLCV to the exact original/review and grant ref."""
    return canonical_sha256(
        {
            "version": 2,
            "symbol": symbol,
            "session": session,
            "adjustment_generation": metadata["adjustment_generation"],
            "original_bar_sha256": metadata["original_bar_sha256"],
            "reviewed_bar_sha256": metadata["reviewed_bar_sha256"],
            "provider_final_evidence": metadata["provider_final_evidence"],
            "finality_grant_ref": metadata["finality_grant_ref"],
            "original_session_timestamp": metadata["original_session_timestamp"],
            **{key: decimal_string(metadata[key]) for key in OHLCV},
        }
    )


def binding_valid(symbol: str, session: str, metadata: dict[str, Any]) -> bool:
    """Legacy rows remain readable; any new binding marker requires all fields."""
    if not any(key in metadata for key in BINDING_KEYS):
        return True
    try:
        return (
            type(metadata["finality_binding_version"]) is int
            and metadata["finality_binding_version"] == 2
            and metadata["provider_final"] is True
            and type(metadata["original_session_timestamp"]) is int
            and datetime.fromtimestamp(metadata["original_session_timestamp"], UTC)
            .astimezone(NEW_YORK)
            .date()
            .isoformat()
            == session
            and is_digest(metadata["original_bar_sha256"])
            and metadata["original_bar_sha256"] == metadata["reviewed_bar_sha256"]
            and is_digest(metadata["normalized_bar_sha256"])
            and all(
                isinstance(metadata[key], str) and 1 <= len(metadata[key].strip()) <= limit
                for key, limit in (
                    ("adjustment_generation", 128),
                    ("provider_final_evidence", 512),
                    ("finality_grant_ref", 512),
                )
            )
            and metadata["normalized_bar_sha256"]
            == normalized_bar_sha256(symbol, session, metadata)
        )
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False
