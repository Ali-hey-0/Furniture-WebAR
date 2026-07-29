"""Validation schemas for geometry endpoints."""

from enum import Enum
from typing import Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class GeometryErrorCode(str, Enum):
    INVALID_IMAGE = "invalid_image"
    INVALID_GLB = "invalid_glb"
    INVALID_TEXTURE = "invalid_texture"
    EMPTY_IMAGE = "empty_image"
    EMPTY_GLB = "empty_glb"
    EMPTY_TEXTURE = "empty_texture"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    GENERATION_FAILED = "generation_failed"
    PROCESSING_FAILED = "processing_failed"
    PROCESSING_TIMEOUT = "processing_timeout"
    COMPRESSION_FAILED = "compression_failed"
    COMPRESSION_TIMEOUT = "compression_timeout"
    QA_FAILED = "qa_failed"
    PIPELINE_FAILED = "pipeline_failed"
    AR_BAKE_FAILED = "ar_bake_failed"


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"


class GeometryErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: GeometryErrorCode
    message: str = Field(min_length=1, max_length=500)
    context: Optional[Dict[str, str]] = None


class ErrorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    detail: GeometryErrorDetail


__all__ = [
    "ErrorResponse",
    "GeometryErrorCode",
    "GeometryErrorDetail",
    "HealthResponse",
]
