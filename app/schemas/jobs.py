"""Schemas for asynchronous configurator pipeline jobs."""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.manifest import ConfiguratorManifest


PipelineJobStatus = Literal["processing", "completed", "failed"]


class PipelineJobProgress(BaseModel):
    """Bounded progress information suitable for polling clients."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stage: str = Field(min_length=1, max_length=64)
    percent: int = Field(ge=0, le=100)
    message: str = Field(min_length=1, max_length=300)


class PipelineJobAccepted(BaseModel):
    """HTTP 202 response returned after an upload has been accepted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: str = Field(pattern=r"^job_[a-f0-9]{32}$")
    status: Literal["processing"] = "processing"
    created_at: datetime


class PipelineJobResult(BaseModel):
    """Current job state and the final manifest when processing completes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: str = Field(pattern=r"^job_[a-f0-9]{32}$")
    status: PipelineJobStatus
    created_at: datetime
    updated_at: datetime
    progress: PipelineJobProgress
    manifest: Optional[ConfiguratorManifest] = None
    error: Optional[str] = Field(default=None, max_length=500)


__all__ = [
    "PipelineJobAccepted",
    "PipelineJobProgress",
    "PipelineJobResult",
    "PipelineJobStatus",
]
