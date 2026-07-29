"""Contracts for publishing a configured material variant for WebAR."""

import re
from typing import Dict, Optional
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.schemas.manifest import ConfiguratorManifest


ZONE_NAME_PATTERN = re.compile(r"^zone_[a-z0-9][a-z0-9_-]*$")


class ZoneMaterialOverride(BaseModel):
    """Color and optional PBR maps to embed for one material zone."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    color: Optional[str] = None
    albedo_url: Optional[str] = None
    normal_url: Optional[str] = None
    orm_url: Optional[str] = None

    @field_validator("color")
    @classmethod
    def validate_color(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip().lower()
        if not re.fullmatch(r"#[0-9a-f]{6}", normalized):
            raise ValueError("color must be a six-digit hexadecimal value")
        return normalized

    @field_validator("albedo_url", "normal_url", "orm_url")
    @classmethod
    def validate_texture_url(
        cls, value: Optional[str]
    ) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        parsed = urlparse(normalized)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.username
            or parsed.password
        ):
            raise ValueError(
                "texture override must be an absolute HTTP(S) URL"
            )
        return normalized

    @model_validator(mode="after")
    def require_override(self) -> "ZoneMaterialOverride":
        if not any(
            (
                self.color,
                self.albedo_url,
                self.normal_url,
                self.orm_url,
            )
        ):
            raise ValueError("at least one material override is required")
        return self


class BakeConfiguredAssetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: str = Field(min_length=8, max_length=128)
    zones: Dict[str, ZoneMaterialOverride] = Field(
        min_length=1, max_length=16
    )

    @field_validator("model_id")
    @classmethod
    def validate_model_id(cls, value: str) -> str:
        normalized = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", normalized):
            raise ValueError("model_id contains unsupported characters")
        return normalized

    @field_validator("zones")
    @classmethod
    def validate_zones(
        cls, value: Dict[str, ZoneMaterialOverride]
    ) -> Dict[str, ZoneMaterialOverride]:
        for zone_name in value:
            if not ZONE_NAME_PATTERN.fullmatch(zone_name):
                raise ValueError(
                    "zone names must match zone_<lowercase-name>"
                )
        return value


class BakedAssetResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: str
    geometry_url: str
    usdz_url: Optional[str] = None
    manifest: ConfiguratorManifest


__all__ = [
    "BakeConfiguredAssetRequest",
    "BakedAssetResponse",
    "ZoneMaterialOverride",
]
