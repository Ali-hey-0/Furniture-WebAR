"""In-process asynchronous pipeline job runner with bounded retention."""

import asyncio
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

from app.config import Settings
from app.schemas.jobs import (
    PipelineJobAccepted,
    PipelineJobProgress,
    PipelineJobResult,
)
from app.schemas.manifest import ConfiguratorManifest


LOGGER = logging.getLogger(__name__)
ProgressReporter = Callable[[str, int, str], None]
PipelineJobRunner = Callable[
    [ProgressReporter], Awaitable[ConfiguratorManifest]
]


@dataclass
class _PipelineJobRecord:
    job_id: str
    status: str
    created_at: datetime
    updated_at: datetime
    stage: str
    percent: int
    message: str
    manifest: Optional[ConfiguratorManifest] = None
    error: Optional[str] = None


class PipelineJobManager:
    """Run pipeline coroutines without holding the initiating HTTP request."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or Settings()
        self._records = {}  # type: Dict[str, _PipelineJobRecord]
        self._tasks = {}  # type: Dict[str, asyncio.Task]
        self._lock = asyncio.Lock()
        self._closed = False

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    def _snapshot(self, record: _PipelineJobRecord) -> PipelineJobResult:
        return PipelineJobResult(
            job_id=record.job_id,
            status=record.status,
            created_at=record.created_at,
            updated_at=record.updated_at,
            progress=PipelineJobProgress(
                stage=record.stage,
                percent=record.percent,
                message=record.message,
            ),
            manifest=record.manifest,
            error=record.error,
        )

    def _cleanup_expired_locked(self, now: datetime) -> None:
        cutoff = now - timedelta(
            seconds=self.settings.PIPELINE_JOB_TTL_SECONDS
        )
        removable = [
            job_id
            for job_id, record in self._records.items()
            if record.status != "processing" and record.updated_at < cutoff
        ]
        for job_id in removable:
            self._records.pop(job_id, None)
            self._tasks.pop(job_id, None)

        completed = sorted(
            (
                record
                for record in self._records.values()
                if record.status != "processing"
            ),
            key=lambda record: record.updated_at,
        )
        overflow = max(
            0,
            len(self._records) - self.settings.PIPELINE_MAX_RETAINED_JOBS,
        )
        for record in completed[:overflow]:
            self._records.pop(record.job_id, None)
            self._tasks.pop(record.job_id, None)

    async def submit(
        self, runner: PipelineJobRunner
    ) -> PipelineJobAccepted:
        if not callable(runner):
            raise TypeError("runner must be callable")
        now = self._now()
        job_id = "job_{0}".format(secrets.token_hex(16))
        record = _PipelineJobRecord(
            job_id=job_id,
            status="processing",
            created_at=now,
            updated_at=now,
            stage="queued",
            percent=5,
            message="pipeline job accepted",
        )
        async with self._lock:
            if self._closed:
                raise RuntimeError("pipeline job manager is closed")
            self._cleanup_expired_locked(now)
            self._records[job_id] = record
            task = asyncio.create_task(
                self._execute(record, runner),
                name="pipeline-{0}".format(job_id),
            )
            self._tasks[job_id] = task
        return PipelineJobAccepted(
            job_id=job_id,
            status="processing",
            created_at=now,
        )

    async def _execute(
        self,
        record: _PipelineJobRecord,
        runner: PipelineJobRunner,
    ) -> None:
        def report(stage: str, percent: int, message: str) -> None:
            if record.status != "processing":
                return
            record.stage = str(stage).strip()[:64] or "processing"
            record.percent = max(
                record.percent, min(99, max(0, int(percent)))
            )
            record.message = str(message).strip()[:300] or "processing"
            record.updated_at = self._now()

        report("preparing", 10, "preparing uploaded media")
        try:
            manifest = await runner(report)
        except asyncio.CancelledError:
            record.status = "failed"
            record.stage = "cancelled"
            record.percent = min(record.percent, 99)
            record.message = "pipeline job was cancelled"
            record.error = "pipeline job was cancelled"
            record.updated_at = self._now()
            raise
        except Exception as exc:
            LOGGER.exception(
                "Asynchronous pipeline job failed",
                extra={
                    "event": "pipeline_job_failed",
                    "job_id": record.job_id,
                    "error_type": type(exc).__name__,
                },
            )
            record.status = "failed"
            record.stage = "failed"
            record.percent = min(record.percent, 99)
            record.message = "pipeline processing failed"
            failed_stage = getattr(exc, "stage", None)
            if self.settings.ENVIRONMENT == "development":
                record.error = "{0}: {1}".format(
                    type(exc).__name__, str(exc)
                )[:500]
            elif isinstance(failed_stage, str) and failed_stage.strip():
                # Keep production responses non-sensitive while telling the
                # operator which pipeline boundary failed. Provider details
                # remain in structured backend logs.
                record.error = "asset pipeline failed during {0}".format(
                    failed_stage.strip()[:64]
                )
            else:
                record.error = "asset pipeline processing failed"
            record.updated_at = self._now()
        else:
            record.status = "completed"
            record.stage = "completed"
            record.percent = 100
            record.message = "manifest ready"
            record.manifest = manifest
            record.error = None
            record.updated_at = self._now()
        finally:
            self._tasks.pop(record.job_id, None)

    async def get(self, job_id: str) -> Optional[PipelineJobResult]:
        async with self._lock:
            self._cleanup_expired_locked(self._now())
            record = self._records.get(job_id)
            return None if record is None else self._snapshot(record)

    async def shutdown(self) -> None:
        async with self._lock:
            self._closed = True
            tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


__all__ = [
    "PipelineJobManager",
    "PipelineJobRunner",
    "ProgressReporter",
]
