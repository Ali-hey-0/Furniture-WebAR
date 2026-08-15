"""Canonical configurator manifest returned by the asset pipeline."""

from typing import Dict, List, Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator


class MaterialConfig(BaseModel):
    """URLs for the three runtime PBR textures assigned to one mesh zone."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    albedo_url: str
    normal_url: str
    orm_url: str

    @field_validator("albedo_url", "normal_url", "orm_url")
    @classmethod
    def validate_asset_url(cls, value: str) -> str:
        normalized = value.strip()
        parsed = urlparse(normalized)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("asset URL must be an absolute HTTP(S) URL")
        return normalized


class PhysicalDimensions(BaseModel):
    """Metric, axis-aligned extents used for camera fit and 1:1 WebAR."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    width_m: float = Field(gt=0.0)
    height_m: float = Field(gt=0.0)
    depth_m: float = Field(gt=0.0)


class GeometryProvenance(BaseModel):
    """Non-secret status describing remote generation or explicit fallback."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1, max_length=200)
    fallback_used: bool
    source_count: int = Field(ge=1, le=32)
    provider_errors: List[str] = Field(default_factory=list, max_length=16)
    metric_scale_source: Optional[str] = Field(
        default=None, max_length=100
    )
    uniform_scale_factor: Optional[float] = Field(
        default=None, gt=0.0
    )


class DimensionVarianceRatios(BaseModel):
    """Absolute relative error for each product dimension."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    width_ratio: float = Field(ge=0.0)
    height_ratio: float = Field(ge=0.0)
    depth_ratio: float = Field(ge=0.0)


class ScaleQAMetadata(BaseModel):
    """Operator scale target, measured output, and tolerance diagnostics."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tolerance_ratio: float = Field(gt=0.0, le=1.0)
    within_tolerance: bool
    expected_dimensions: PhysicalDimensions
    measured_dimensions: PhysicalDimensions
    variance_ratios: DimensionVarianceRatios
    ground_axis: Literal["Y"] = "Y"
    ground_offset_m: float = Field(ge=0.0)
    axis_scale_factors: List[float] = Field(
        min_length=3, max_length=3
    )


class ConfiguratorManifest(BaseModel):
    """Immutable client contract for loading one configured furniture model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model_id: str = Field(min_length=8, max_length=128)
    geometry_url: str
    usdz_url: Optional[str] = None
    dimensions: PhysicalDimensions
    geometry_provenance: Optional[GeometryProvenance] = None
    material_mode: Literal["embedded_pbr", "external_maps"] = "external_maps"
    zones: Dict[str, MaterialConfig] = Field(min_length=1)
    payload_size_mb: float = Field(ge=0.0)
    qa_passed: bool
    qa_status: Literal["passed", "scale_warning"] = "passed"
    scale_qa: Optional[ScaleQAMetadata] = None

    @field_validator("model_id")
    @classmethod
    def validate_model_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("model_id must not be empty")
        allowed_characters = frozenset(
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
        )
        if any(character not in allowed_characters for character in normalized):
            raise ValueError("model_id contains unsupported characters")
        return normalized

    @field_validator("geometry_url")
    @classmethod
    def validate_geometry_url(cls, value: str) -> str:
        normalized = value.strip()
        parsed = urlparse(normalized)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("geometry_url must be an absolute HTTP(S) URL")
        return normalized

    @field_validator("usdz_url")
    @classmethod
    def validate_usdz_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        parsed = urlparse(normalized)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("usdz_url must be an absolute HTTP(S) URL")
        if not parsed.path.lower().endswith(".usdz"):
            raise ValueError("usdz_url must reference a .usdz asset")
        return normalized

    @field_validator("zones")
    @classmethod
    def validate_zone_names(
        cls, zones: Dict[str, MaterialConfig]
    ) -> Dict[str, MaterialConfig]:
        if "zone_body" not in zones:
            raise ValueError("zones must contain zone_body")
        for zone_name in zones:
            if zone_name not in ("zone_body", "zone_legs"):
                raise ValueError(
                    "unsupported material zone: {0}".format(zone_name)
                )
        return zones

__all__ = [
    "ConfiguratorManifest",
    "DimensionVarianceRatios",
    "GeometryProvenance",
    "MaterialConfig",
    "PhysicalDimensions",
    "ScaleQAMetadata",
]
