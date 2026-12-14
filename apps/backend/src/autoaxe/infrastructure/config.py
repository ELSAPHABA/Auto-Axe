from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Phase 0 deliberately refuses non-fixture environments."""

    model_config = SettingsConfigDict(env_prefix="AUTOAXE_", extra="ignore")
    environment: Literal["fixture"] = "fixture"
    live_enabled: Literal[False] = False
    external_mcp_enabled: Literal[False] = False
    bff_pool_enabled: bool = False
    bff_pool_min_size: int = Field(default=1, ge=1, le=4)
    bff_pool_max_size: int = Field(default=4, ge=1, le=4)
    bff_pool_max_waiting: int = Field(default=8, ge=1, le=8)
    bff_pool_acquire_timeout: float = Field(default=2.0, gt=0, le=2.0)

    @field_validator("bff_pool_enabled", mode="before")
    @classmethod
    def explicit_pool_opt_in(cls, value: object) -> object:
        if isinstance(value, str) and value.lower() in {"true", "false"}:
            return value.lower() == "true"
        if isinstance(value, bool):
            return value
        raise ValueError("BFF pool requires explicit true or false")

    @model_validator(mode="after")
    def pool_size_order(self) -> "Settings":
        if self.bff_pool_min_size > self.bff_pool_max_size:
            raise ValueError("BFF pool minimum exceeds maximum")
        return self

    @field_validator("live_enabled", "external_mcp_enabled", mode="before")
    @classmethod
    def explicit_false(cls, value: object) -> object:
        if isinstance(value, str) and value.lower() == "false":
            return False
        # Reject integer zero and every other truthy or ambiguous setting.
        if value is not False:
            raise ValueError("Phase 0 requires explicit false")
        return value
