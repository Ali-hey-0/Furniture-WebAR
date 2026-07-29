"""Private HTTP boundary for the single-concurrency Blender worker."""

import asyncio
import hmac
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from app.config import Settings
from app.services.ar_export_service import (
    ARExportError,
    ARExportService,
    ARExportTimeoutError,
)
from app.services.blender_service import (
    BlenderPipelineService,
    BlenderProcessingError,
    BlenderProcessTimeoutError,
)


def _secret_value(secret: object) -> Optional[str]:
    if secret is None:
        return None
    if hasattr(secret, "get_secret_value"):
        value = str(secret.get_secret_value()).strip()
    else:
        value = str(secret).strip()
    return value or None


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    settings = Settings()
    if settings.BLENDER_WORKER_URL is not None:
        raise RuntimeError(
            "BLENDER_WORKER_URL must be empty inside the Blender worker"
        )
    application.state.settings = settings
    application.state.worker_token = _secret_value(
        settings.BLENDER_WORKER_TOKEN
    )
    application.state.pipeline = BlenderPipelineService(settings=settings)
    application.state.ar_exporter = ARExportService(settings=settings)
    application.state.process_semaphore = asyncio.Semaphore(
        settings.MAX_BLENDER_WORKERS
    )
    try:
        yield
    finally:
        try:
            await application.state.ar_exporter.aclose()
        finally:
            await application.state.pipeline.aclose()


app = FastAPI(
    title="ARCore private Blender worker",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


@app.get("/health")
async def health(request: Request) -> dict:
    settings = request.app.state.settings
    return {
        "status": "ok",
        "max_blender_workers": settings.MAX_BLENDER_WORKERS,
    }


@app.post("/process")
async def process_glb(request: Request) -> Response:
    input_glb = await _read_authorized_glb(request)
    pipeline = request.app.state.pipeline
    try:
        async with request.app.state.process_semaphore:
            output_glb = await pipeline.process_glb(input_glb)
    except BlenderProcessTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except (BlenderProcessingError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(
        content=output_glb,
        media_type="model/gltf-binary",
        headers={"Cache-Control": "no-store"},
    )


async def _read_authorized_glb(request: Request) -> bytes:
    expected_token = request.app.state.worker_token
    provided_token = request.headers.get("x-internal-token", "")
    if expected_token is not None and not hmac.compare_digest(
        provided_token, expected_token
    ):
        raise HTTPException(status_code=401, detail="invalid worker token")

    settings = request.app.state.settings
    declared_size = request.headers.get("content-length")
    if declared_size is not None:
        try:
            content_length = int(declared_size)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="invalid Content-Length"
            ) from exc
        if content_length > settings.MAX_GENERATED_GLB_BYTES:
            raise HTTPException(status_code=413, detail="GLB is too large")

    chunks = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > settings.MAX_GENERATED_GLB_BYTES:
            raise HTTPException(status_code=413, detail="GLB is too large")
        chunks.append(chunk)
    input_glb = b"".join(chunks)
    if not input_glb:
        raise HTTPException(status_code=422, detail="GLB body is empty")
    return input_glb


@app.post("/export-usdz")
async def export_usdz(request: Request) -> Response:
    input_glb = await _read_authorized_glb(request)
    exporter = request.app.state.ar_exporter
    try:
        async with request.app.state.process_semaphore:
            result = await exporter.export_glb(input_glb)
    except ARExportTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except (ARExportError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return Response(
        content=result.data,
        media_type="model/vnd.usdz+zip",
        headers={
            "Cache-Control": "no-store",
            "X-AR-Fallback": str(result.fallback_used).lower(),
        },
    )


__all__ = ["app"]
