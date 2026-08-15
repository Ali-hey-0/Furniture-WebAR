"""FastAPI application entry point."""

import asyncio
import json
import logging
import mimetypes
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, List, Optional, Union

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings, get_settings
from app.schemas.calibration import OperatorDimensions
from app.schemas.catalog import ProductCatalogResponse, StoredProduct
from app.schemas.ar_bake import (
    BakeConfiguredAssetRequest,
    BakedAssetResponse,
)
from app.schemas.geometry import GeometryErrorCode, HealthResponse
from app.schemas.jobs import PipelineJobAccepted, PipelineJobResult
from app.schemas.manifest import ConfiguratorManifest
from app.services.blender_service import (
    BlenderPipelineService,
    BlenderProcessingError,
    BlenderProcessTimeoutError,
)
from app.services.ar_export_service import (
    ARExportError,
    ARExportService,
    ARExportTimeoutError,
)
from app.services.geometry_service import GeometryGenerationError, GeometryGenerator
from app.services.media_service import MediaInputProcessor, MediaProcessingError
from app.services.job_service import PipelineJobManager, ProgressReporter
from app.services.material_bake_service import (
    MaterialBakeError,
    MaterialBakeService,
)
from app.services.pipeline_orchestrator import (
    PipelineExecutionError,
    PipelineOrchestrator,
    PipelineQAFailure,
)
from app.services.qa_validator import QAGateValidator
from app.services.storage_service import (
    StorageAssetNotFound,
    StorageAssetReadError,
    StorageService,
)
from app.services.texture_service import (
    KTX2CompressionService,
    TextureCompressionError,
    TextureCompressionTimeoutError,
    extract_fallback_png,
    is_fallback_ktx2,
)


LOGGER = logging.getLogger(__name__)
ALLOWED_IMAGE_CONTENT_TYPES = {
    "image/jpeg",
    "image/jfif",
    "image/jpg",
    "image/png",
    "image/webp",
}
ALLOWED_GLB_CONTENT_TYPES = {
    "application/octet-stream",
    "model/gltf-binary",
}
ALLOWED_VIDEO_CONTENT_TYPES = {
    "video/mp4",
    "video/webm",
}
TRIPO_VIEW_ORDER = ("front", "left", "back", "right")
MODEL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
JOB_ID_PATTERN = re.compile(r"^job_[a-f0-9]{32}$")
UPLOAD_READ_CHUNK_BYTES = 1024 * 1024


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    geometry_generator = GeometryGenerator(settings=settings)
    blender_pipeline = BlenderPipelineService(settings=settings)
    ar_export_service = ARExportService(settings=settings)
    texture_compressor = KTX2CompressionService(settings=settings)
    qa_validator = QAGateValidator(settings=settings)
    storage_service = StorageService(settings=settings)
    media_processor = MediaInputProcessor(settings=settings)
    job_manager = PipelineJobManager(settings=settings)
    material_bake_service = MaterialBakeService(
        storage_service=storage_service,
        ar_export_service=ar_export_service,
        settings=settings,
        qa_validator=qa_validator,
    )
    pipeline_orchestrator = PipelineOrchestrator(
        geometry_generator=geometry_generator,
        blender_pipeline=blender_pipeline,
        texture_compressor=texture_compressor,
        qa_validator=qa_validator,
        storage_service=storage_service,
        settings=settings,
        ar_export_service=ar_export_service,
    )
    application.state.settings = settings
    application.state.geometry_generator = geometry_generator
    application.state.blender_pipeline = blender_pipeline
    application.state.ar_export_service = ar_export_service
    application.state.texture_compressor = texture_compressor
    application.state.qa_validator = qa_validator
    application.state.storage_service = storage_service
    application.state.media_processor = media_processor
    application.state.pipeline_job_manager = job_manager
    application.state.material_bake_service = material_bake_service
    application.state.pipeline_orchestrator = pipeline_orchestrator
    try:
        yield
    finally:
        try:
            await job_manager.shutdown()
        finally:
            try:
                await storage_service.aclose()
            finally:
                try:
                    await material_bake_service.aclose()
                finally:
                    try:
                        await ar_export_service.aclose()
                    finally:
                        try:
                            await blender_pipeline.aclose()
                        finally:
                            await geometry_generator.aclose()


app = FastAPI(
    title="Furniture WebAR API",
    version="1.0.0",
    lifespan=lifespan,
)
_application_settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_application_settings.cors_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Accept", "Content-Type"],
    expose_headers=["Content-Disposition", "X-AR-Fallback", "X-KTX2-Fallback"],
    max_age=600,
)
mimetypes.add_type("model/vnd.usdz+zip", ".usdz")
mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("image/ktx2", ".ktx2")
_static_storage_directory = StorageService.resolve_local_storage_dir(
    Path(_application_settings.LOCAL_STORAGE_DIR)
)
app.mount(
    "/static",
    StaticFiles(
        directory=str(_static_storage_directory),
        check_dir=False,
    ),
    name="static",
)


def get_geometry_generator(request: Request) -> GeometryGenerator:
    generator = getattr(request.app.state, "geometry_generator", None)
    if generator is None:
        raise RuntimeError("geometry generator is not initialized")
    return generator


def get_blender_pipeline(request: Request) -> BlenderPipelineService:
    pipeline = getattr(request.app.state, "blender_pipeline", None)
    if pipeline is None:
        raise RuntimeError("Blender pipeline is not initialized")
    return pipeline


def get_ar_export_service(request: Request) -> ARExportService:
    service = getattr(request.app.state, "ar_export_service", None)
    if service is None:
        raise RuntimeError("AR export service is not initialized")
    return service


def get_texture_compressor(request: Request) -> KTX2CompressionService:
    compressor = getattr(request.app.state, "texture_compressor", None)
    if compressor is None:
        raise RuntimeError("texture compressor is not initialized")
    return compressor


def get_pipeline_orchestrator(request: Request) -> PipelineOrchestrator:
    orchestrator = getattr(
        request.app.state, "pipeline_orchestrator", None
    )
    if orchestrator is None:
        raise RuntimeError("pipeline orchestrator is not initialized")
    return orchestrator


def get_media_processor(request: Request) -> MediaInputProcessor:
    processor = getattr(request.app.state, "media_processor", None)
    if processor is None:
        raise RuntimeError("media input processor is not initialized")
    return processor


def get_pipeline_job_manager(request: Request) -> PipelineJobManager:
    manager = getattr(request.app.state, "pipeline_job_manager", None)
    if manager is None:
        raise RuntimeError("pipeline job manager is not initialized")
    return manager


def get_material_bake_service(request: Request) -> MaterialBakeService:
    service = getattr(request.app.state, "material_bake_service", None)
    if service is None:
        raise RuntimeError("material bake service is not initialized")
    return service


def get_storage_service(request: Request) -> StorageService:
    """Return the shared authenticated object-storage service."""

    service = getattr(request.app.state, "storage_service", None)
    if service is None:
        raise RuntimeError("storage service is not initialized")
    return service


def _error_detail(code: GeometryErrorCode, message: str) -> dict:
    return {"code": code.value, "message": message}


async def _read_upload_with_limit(
    upload: UploadFile,
    maximum_bytes: int,
    payload_name: str = "image",
    empty_code: GeometryErrorCode = GeometryErrorCode.EMPTY_IMAGE,
) -> bytes:
    chunks = []
    total_bytes = 0
    while True:
        chunk = await upload.read(UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > maximum_bytes:
            raise HTTPException(
                status_code=413,
                detail=_error_detail(
                    GeometryErrorCode.PAYLOAD_TOO_LARGE,
                    "{0} exceeds maximum upload size of {1} bytes".format(
                        payload_name, maximum_bytes
                    )
                ),
            )
        chunks.append(chunk)
    if total_bytes == 0:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(
                empty_code,
                "uploaded {0} must not be empty".format(payload_name),
            ),
        )
    return b"".join(chunks)


@app.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    return HealthResponse(status="ok")


@app.api_route(
    "/api/v1/assets/{asset_key:path}",
    methods=["GET", "HEAD"],
    response_class=Response,
    include_in_schema=False,
)
async def download_asset(
    asset_key: str,
    request: Request,
    storage_service: StorageService = Depends(get_storage_service),
) -> Response:
    """Serve immutable GLB/USDZ/PBR objects through the authenticated backend.

    The browser-facing Next.js process cannot reliably reach every S3 endpoint
    from an isolated container.  Keeping this hop inside FastAPI means the
    already-working boto3 connection is reused and no storage credentials are
    ever exposed to the browser.
    """

    try:
        asset = await storage_service.download_bytes(
            asset_key,
            range_header=request.headers.get("range"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=416, detail=str(exc)) from exc
    except StorageAssetNotFound as exc:
        raise HTTPException(status_code=404, detail="asset not found") from exc
    except StorageAssetReadError as exc:
        LOGGER.exception(
            "Asset download failed",
            extra={
                "event": "asset_download_failed",
                "asset_key": asset_key,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=502, detail="asset storage is temporarily unavailable"
        ) from exc

    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "public, max-age=31536000, immutable",
        "Content-Disposition": "inline",
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
        "Access-Control-Allow-Headers": "Range, If-None-Match, If-Modified-Since",
        "Access-Control-Expose-Headers": "Accept-Ranges, Content-Length, Content-Range, ETag",
        "Cross-Origin-Resource-Policy": "cross-origin",
    }
    if asset.etag:
        headers["ETag"] = asset.etag
    if asset.last_modified:
        headers["Last-Modified"] = asset.last_modified
    if asset.content_range:
        headers["Content-Range"] = asset.content_range
    if asset.total_length is not None:
        headers["Content-Length"] = str(
            len(asset.data) if asset.status_code == 206 else asset.total_length
        )
    return Response(
        content=None if request.method == "HEAD" else asset.data,
        status_code=asset.status_code,
        media_type=asset.content_type,
        headers=headers,
    )


@app.post(
    "/api/v1/geometry/generate",
    response_class=Response,
    responses={
        200: {
            "content": {"model/gltf-binary": {}},
            "description": "Generated GLB 2.0 binary",
        },
        400: {"description": "Invalid or empty image"},
        413: {"description": "Image exceeds configured upload limit"},
        415: {"description": "Unsupported image media type"},
        502: {"description": "All geometry providers failed"},
    },
)
async def generate_geometry(
    image: UploadFile = File(...),
    generator: GeometryGenerator = Depends(get_geometry_generator),
    settings: Settings = Depends(get_settings),
) -> Response:
    content_type = (image.content_type or "").lower().split(";", 1)[0].strip()
    if content_type not in ALLOWED_IMAGE_CONTENT_TYPES:
        await image.close()
        raise HTTPException(
            status_code=415,
            detail=_error_detail(
                GeometryErrorCode.UNSUPPORTED_MEDIA_TYPE,
                "image must be PNG, JPEG, or WebP",
            ),
        )

    try:
        image_bytes = await _read_upload_with_limit(
            image, settings.MAX_UPLOAD_BYTES
        )
        glb_bytes = await generator.generate_mesh_from_image(image_bytes)
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(
                GeometryErrorCode.INVALID_IMAGE,
                str(exc),
            ),
        ) from exc
    except GeometryGenerationError as exc:
        LOGGER.exception(
            "Geometry generation request failed",
            extra={
                "event": "geometry_generation_request_failed",
                "provider_failure_count": len(exc.provider_errors),
            },
        )
        client_message = "geometry generation is temporarily unavailable"
        if settings.ENVIRONMENT == "development" and exc.provider_errors:
            client_message = "{0}: {1}".format(
                client_message,
                "; ".join(exc.provider_errors)[:350],
            )
        raise HTTPException(
            status_code=502,
            detail=_error_detail(
                GeometryErrorCode.GENERATION_FAILED,
                client_message,
            ),
        ) from exc
    finally:
        await image.close()

    return Response(
        content=glb_bytes,
        media_type="model/gltf-binary",
        headers={
            "Content-Disposition": 'attachment; filename="generated_mesh.glb"',
            "Cache-Control": "no-store",
        },
    )


@app.post(
    "/api/v1/geometry/process-zones",
    response_class=Response,
    responses={
        200: {
            "content": {"model/gltf-binary": {}},
            "description": "UV-unwrapped and zoned GLB 2.0 binary",
        },
        400: {"description": "Invalid or empty GLB"},
        413: {"description": "GLB exceeds configured upload limit"},
        415: {"description": "Unsupported GLB media type"},
        500: {"description": "Blender processing failed"},
        504: {"description": "Blender processing timed out"},
    },
)
async def process_geometry_zones(
    mesh: UploadFile = File(...),
    blender_pipeline: BlenderPipelineService = Depends(get_blender_pipeline),
    settings: Settings = Depends(get_settings),
) -> Response:
    content_type = (mesh.content_type or "").lower().split(";", 1)[0].strip()
    if content_type not in ALLOWED_GLB_CONTENT_TYPES:
        await mesh.close()
        raise HTTPException(
            status_code=415,
            detail=_error_detail(
                GeometryErrorCode.UNSUPPORTED_MEDIA_TYPE,
                "mesh must be a binary GLB",
            ),
        )

    try:
        input_glb_bytes = await _read_upload_with_limit(
            mesh,
            settings.MAX_GENERATED_GLB_BYTES,
            payload_name="GLB",
            empty_code=GeometryErrorCode.EMPTY_GLB,
        )
        output_glb_bytes = await blender_pipeline.process_glb(input_glb_bytes)
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(GeometryErrorCode.INVALID_GLB, str(exc)),
        ) from exc
    except BlenderProcessTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail=_error_detail(
                GeometryErrorCode.PROCESSING_TIMEOUT,
                "mesh zoning exceeded the processing deadline",
            ),
        ) from exc
    except BlenderProcessingError as exc:
        LOGGER.error(
            "Blender mesh zoning request failed",
            extra={
                "event": "blender_processing_request_failed",
                "error_message": str(exc),
            },
        )
        raise HTTPException(
            status_code=500,
            detail=_error_detail(
                GeometryErrorCode.PROCESSING_FAILED,
                "mesh zoning failed",
            ),
        ) from exc
    finally:
        await mesh.close()

    return Response(
        content=output_glb_bytes,
        media_type="model/gltf-binary",
        headers={
            "Content-Disposition": 'attachment; filename="zoned_mesh.glb"',
            "Cache-Control": "no-store",
        },
    )


@app.post(
    "/api/v1/ar/export-usdz",
    response_class=Response,
    responses={
        200: {
            "content": {"model/vnd.usdz+zip": {}},
            "description": "Apple Quick Look USDZ package",
        },
        400: {"description": "Invalid or empty GLB"},
        413: {"description": "GLB exceeds configured upload limit"},
        415: {"description": "Unsupported GLB media type"},
        500: {"description": "USDZ export failed"},
        504: {"description": "USDZ export timed out"},
    },
)
async def export_usdz(
    mesh: UploadFile = File(...),
    exporter: ARExportService = Depends(get_ar_export_service),
    settings: Settings = Depends(get_settings),
) -> Response:
    content_type = (mesh.content_type or "").lower().split(";", 1)[0].strip()
    if content_type not in ALLOWED_GLB_CONTENT_TYPES:
        await mesh.close()
        raise HTTPException(
            status_code=415,
            detail=_error_detail(
                GeometryErrorCode.UNSUPPORTED_MEDIA_TYPE,
                "mesh must be a binary GLB",
            ),
        )

    try:
        input_glb_bytes = await _read_upload_with_limit(
            mesh,
            settings.MAX_GENERATED_GLB_BYTES,
            payload_name="GLB",
            empty_code=GeometryErrorCode.EMPTY_GLB,
        )
        export_result = await exporter.export_glb(input_glb_bytes)
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(GeometryErrorCode.INVALID_GLB, str(exc)),
        ) from exc
    except ARExportTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail=_error_detail(
                GeometryErrorCode.PROCESSING_TIMEOUT,
                "USDZ export exceeded the processing deadline",
            ),
        ) from exc
    except ARExportError as exc:
        LOGGER.error(
            "USDZ export request failed",
            extra={
                "event": "usdz_export_request_failed",
                "error_message": str(exc),
            },
        )
        raise HTTPException(
            status_code=500,
            detail=_error_detail(
                GeometryErrorCode.PROCESSING_FAILED,
                "USDZ export failed",
            ),
        ) from exc
    finally:
        await mesh.close()

    headers = {
        "Content-Disposition": 'inline; filename="furniture.usdz"',
        "Cache-Control": "private, max-age=300",
    }
    if export_result.fallback_used:
        headers["X-AR-Fallback"] = "fixture"
    return Response(
        content=export_result.data,
        media_type="model/vnd.usdz+zip",
        headers=headers,
    )


@app.post(
    "/api/v1/textures/compress",
    response_class=Response,
    responses={
        200: {
            "content": {"image/ktx2": {}, "image/png": {}},
            "description": "UASTC KTX2 or explicit PNG fallback",
        },
        400: {"description": "Invalid texture or map type"},
        413: {"description": "Texture exceeds configured upload limit"},
        415: {"description": "Unsupported texture media type"},
        500: {"description": "Texture compression failed"},
        504: {"description": "Texture compression timed out"},
    },
)
async def compress_texture(
    file: UploadFile = File(...),
    map_type: str = Form("albedo"),
    compressor: KTX2CompressionService = Depends(get_texture_compressor),
    settings: Settings = Depends(get_settings),
) -> Response:
    content_type = (file.content_type or "").lower().split(";", 1)[0].strip()
    if content_type not in ALLOWED_IMAGE_CONTENT_TYPES:
        await file.close()
        raise HTTPException(
            status_code=415,
            detail=_error_detail(
                GeometryErrorCode.UNSUPPORTED_MEDIA_TYPE,
                "texture must be PNG, JPEG, or WebP",
            ),
        )

    try:
        image_bytes = await _read_upload_with_limit(
            file,
            settings.MAX_UPLOAD_BYTES,
            payload_name="texture",
            empty_code=GeometryErrorCode.EMPTY_TEXTURE,
        )
        ktx2_bytes = await compressor.compress_pbr_map(
            image_bytes, map_type=map_type
        )
    except HTTPException:
        raise
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(
                GeometryErrorCode.INVALID_TEXTURE,
                str(exc),
            ),
        ) from exc
    except TextureCompressionTimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail=_error_detail(
                GeometryErrorCode.COMPRESSION_TIMEOUT,
                "texture compression exceeded the processing deadline",
            ),
        ) from exc
    except TextureCompressionError as exc:
        LOGGER.error(
            "Texture compression request failed",
            extra={
                "event": "texture_compression_request_failed",
                "map_type": map_type,
                "error_message": str(exc),
            },
        )
        raise HTTPException(
            status_code=500,
            detail=_error_detail(
                GeometryErrorCode.COMPRESSION_FAILED,
                "texture compression failed",
            ),
        ) from exc
    finally:
        await file.close()

    response_content = ktx2_bytes
    response_media_type = "image/ktx2"
    response_extension = "ktx2"
    response_headers = {"Cache-Control": "no-store"}
    if is_fallback_ktx2(ktx2_bytes):
        response_headers["X-KTX2-Fallback"] = "png"
        response_content = extract_fallback_png(ktx2_bytes)
        response_media_type = "image/png"
        response_extension = "png"
    response_headers["Content-Disposition"] = (
        'attachment; filename="{0}.{1}"'.format(
            map_type.strip().lower(), response_extension
        )
    )
    return Response(
        content=response_content,
        media_type=response_media_type,
        headers=response_headers,
    )


@app.post(
    "/api/v1/products",
    response_model=Union[ConfiguratorManifest, PipelineJobAccepted],
    status_code=202,
    responses={
        200: {"description": "Created product manifest when sync=true"},
        202: {"description": "Product processing job accepted"},
        400: {"description": "Invalid source or physical dimensions"},
        422: {"description": "Generated assets failed validation"},
    },
)
@app.post(
    "/api/v1/pipeline/process",
    response_model=Union[ConfiguratorManifest, PipelineJobAccepted],
    status_code=202,
    responses={
        200: {"description": "QA-approved manifest when sync=true"},
        202: {"description": "Pipeline job accepted"},
        400: {"description": "Invalid or empty source image"},
        413: {"description": "Image exceeds configured upload limit"},
        415: {"description": "Unsupported image media type"},
        422: {"description": "Generated assets failed the QA gate"},
        500: {"description": "Pipeline execution failed"},
    },
)
async def process_pipeline(
    response: Response,
    sync: bool = Query(
        False,
        description="Execute inline and return a manifest for test/admin use.",
    ),
    image: Optional[UploadFile] = File(None),
    files: Optional[List[UploadFile]] = File(None),
    video: Optional[UploadFile] = File(None),
    material_category: str = Form("fabric"),
    dimensions: Optional[str] = Form(
        None,
        description=(
            'Operator dimensions JSON: {"length":220,"width":128,'
            '"height":94,"unit":"cm"}'
        ),
    ),
    view_order: Optional[str] = Form(
        None,
        description=(
            'Ordered multiview labels JSON: ["front","left","back","right"]'
        ),
    ),
    target_roi_corners: Optional[str] = Form(None),
    orchestrator: PipelineOrchestrator = Depends(get_pipeline_orchestrator),
    media_processor: MediaInputProcessor = Depends(get_media_processor),
    job_manager: PipelineJobManager = Depends(get_pipeline_job_manager),
    settings: Settings = Depends(get_settings),
) -> Union[ConfiguratorManifest, PipelineJobAccepted]:
    image_uploads = []  # type: List[UploadFile]
    if image is not None:
        image_uploads.append(image)
    if files:
        image_uploads.extend(files)
    all_uploads = list(image_uploads)
    if video is not None:
        all_uploads.append(video)
    if not all_uploads:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(
                GeometryErrorCode.EMPTY_IMAGE,
                "provide image, files, or video multipart input",
            ),
        )
    if len(image_uploads) > settings.MAX_INPUT_VIEWS:
        for upload in all_uploads:
            await upload.close()
        raise HTTPException(
            status_code=400,
            detail=_error_detail(
                GeometryErrorCode.INVALID_IMAGE,
                "image view count exceeds configured maximum of {0}".format(
                    settings.MAX_INPUT_VIEWS
                ),
            ),
        )
    for upload in image_uploads:
        content_type = (
            (upload.content_type or "").lower().split(";", 1)[0].strip()
        )
        if content_type not in ALLOWED_IMAGE_CONTENT_TYPES:
            for item in all_uploads:
                await item.close()
            raise HTTPException(
                status_code=415,
                detail=_error_detail(
                    GeometryErrorCode.UNSUPPORTED_MEDIA_TYPE,
                    "all images must be PNG, JPEG, or WebP",
                ),
            )
    if video is not None:
        video_content_type = (
            (video.content_type or "").lower().split(";", 1)[0].strip()
        )
        video_extension = Path(video.filename or "").suffix.lower()
        if (
            video_content_type not in ALLOWED_VIDEO_CONTENT_TYPES
            or video_extension not in (".mp4", ".webm")
        ):
            for item in all_uploads:
                await item.close()
            raise HTTPException(
                status_code=415,
                detail=_error_detail(
                    GeometryErrorCode.UNSUPPORTED_MEDIA_TYPE,
                    "video must be MP4 or WebM",
                ),
            )

    try:
        uploaded_images = [
            await _read_upload_with_limit(
                upload,
                settings.MAX_UPLOAD_BYTES,
                payload_name="image view",
            )
            for upload in image_uploads
        ]
        uploaded_video = None  # type: Optional[bytes]
        video_extension = ""
        if video is not None:
            uploaded_video = await _read_upload_with_limit(
                video,
                settings.MAX_VIDEO_UPLOAD_BYTES,
                payload_name="video",
            )
            video_extension = Path(video.filename or "").suffix.lower()

        parsed_target_roi = None
        if target_roi_corners is not None:
            try:
                parsed_target_roi = json.loads(target_roi_corners)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "target_roi_corners must be valid JSON"
                ) from exc
        parsed_operator_dimensions = None  # type: Optional[OperatorDimensions]
        if dimensions is not None:
            try:
                parsed_operator_dimensions = (
                    OperatorDimensions.model_validate_json(dimensions)
                )
            except ValueError as exc:
                raise ValueError(
                    "dimensions must be valid centimetre dimension JSON"
                ) from exc
        parsed_view_order = None  # type: Optional[List[str]]
        if view_order is not None:
            try:
                decoded_view_order = json.loads(view_order)
            except json.JSONDecodeError as exc:
                raise ValueError("view_order must be valid JSON") from exc
            if not isinstance(decoded_view_order, list) or any(
                not isinstance(item, str) for item in decoded_view_order
            ):
                raise ValueError("view_order must be a JSON array of labels")
            parsed_view_order = [item.strip().lower() for item in decoded_view_order]
            if (
                len(parsed_view_order) != len(uploaded_images)
                or len(parsed_view_order) != len(TRIPO_VIEW_ORDER)
                or set(parsed_view_order) != set(TRIPO_VIEW_ORDER)
            ):
                raise ValueError(
                    "four multiview images are required in front/left/back/right order"
                )
        if (
            settings.REQUIRE_FOUR_VIEWS
            and uploaded_video is None
            and (
                len(uploaded_images) != len(TRIPO_VIEW_ORDER)
                or parsed_view_order is None
            )
        ):
            raise HTTPException(
                status_code=422,
                detail=_error_detail(
                    GeometryErrorCode.INVALID_IMAGE,
                    "high-quality generation requires four labelled images "
                    "in front/left/back/right order",
                ),
            )
        if (
            settings.REQUIRE_OPERATOR_DIMENSIONS
            and parsed_operator_dimensions is None
        ):
            raise HTTPException(
                status_code=422,
                detail=_error_detail(
                    GeometryErrorCode.QA_FAILED,
                    "physical dimensions are required for a 1:1 calibrated asset",
                ),
            )

        async def execute_pipeline(
            report: ProgressReporter,
        ) -> ConfiguratorManifest:
            source_images = list(uploaded_images)
            if parsed_view_order is not None:
                source_by_direction = dict(
                    zip(parsed_view_order, source_images)
                )
                source_images = [
                    source_by_direction[direction]
                    for direction in TRIPO_VIEW_ORDER
                ]
            if uploaded_video is not None:
                report("media", 12, "extracting diverse video keyframes")
                video_frames = (
                    await asyncio.get_running_loop().run_in_executor(
                        None,
                        media_processor.extract_keyframes,
                        uploaded_video,
                        video_extension,
                    )
                )
                source_images.extend(video_frames)
            if settings.REQUIRE_FOUR_VIEWS:
                if len(source_images) < len(TRIPO_VIEW_ORDER):
                    raise MediaProcessingError(
                        "high-quality generation requires four usable views"
                    )
                # The native provider contract has exactly four positional
                # slots. Do not send an atlas or silently fall back to the
                # first photograph in production quality mode.
                source_images = source_images[: len(TRIPO_VIEW_ORDER)]
            if len(source_images) > settings.MAX_INPUT_VIEWS:
                source_images = source_images[: settings.MAX_INPUT_VIEWS]
                LOGGER.info(
                    "Input views bounded to configured maximum",
                    extra={
                        "event": "pipeline_views_bounded",
                        "maximum_views": settings.MAX_INPUT_VIEWS,
                    },
                )
            if not source_images:
                raise MediaProcessingError(
                    "uploaded media produced no usable image frames"
                )
            process_sources = getattr(orchestrator, "process_sources", None)
            if callable(process_sources):
                process_kwargs = {
                    "material_category": material_category,
                    "target_roi_corners_px": parsed_target_roi,
                    "progress_callback": report,
                }
                if parsed_operator_dimensions is not None:
                    process_kwargs["operator_dimensions"] = (
                        parsed_operator_dimensions
                    )
                while True:
                    try:
                        return await process_sources(
                            source_images, **process_kwargs
                        )
                    except TypeError as exc:
                        # Preserve compatibility with injected legacy/test
                        # orchestrators while production uses the full
                        # calibration/progress contract.
                        message = str(exc)
                        removable_keyword = next(
                            (
                                keyword
                                for keyword in (
                                    "operator_dimensions",
                                    "progress_callback",
                                )
                                if keyword in message
                                and keyword in process_kwargs
                            ),
                            None,
                        )
                        if removable_keyword is None:
                            raise
                        process_kwargs.pop(removable_keyword)
            return await orchestrator.process(
                source_images[0], material_category=material_category
            )

        if not sync:
            accepted = await job_manager.submit(execute_pipeline)
            response.status_code = 202
            return accepted

        response.status_code = 200
        return await execute_pipeline(
            lambda _stage, _percent, _message: None
        )
    except HTTPException:
        raise
    except PipelineQAFailure as exc:
        LOGGER.warning(
            "Pipeline request rejected by QA: %s",
            "; ".join(exc.qa_errors),
            extra={
                "event": "pipeline_request_qa_failed",
                "qa_errors": list(exc.qa_errors),
            },
        )
        qa_message = "generated assets failed quality validation"
        if settings.ENVIRONMENT == "development":
            qa_message = "{0}: {1}".format(
                qa_message,
                "; ".join(exc.qa_errors)[:400],
            )
        raise HTTPException(
            status_code=422,
            detail=_error_detail(
                GeometryErrorCode.QA_FAILED,
                qa_message,
            ),
        ) from exc
    except MediaProcessingError as exc:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(
                GeometryErrorCode.INVALID_IMAGE,
                str(exc),
            ),
        ) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=_error_detail(
                GeometryErrorCode.INVALID_IMAGE,
                str(exc),
            ),
        ) from exc
    except PipelineExecutionError as exc:
        LOGGER.exception(
            "Pipeline request failed",
            extra={
                "event": "pipeline_request_failed",
                "stage": exc.stage,
                "error_message": str(exc),
            },
        )
        client_message = "asset pipeline failed during {0}".format(exc.stage)
        if settings.ENVIRONMENT == "development" and exc.diagnostics:
            client_message = "{0}: {1}".format(
                client_message,
                "; ".join(exc.diagnostics)[:300],
            )
        raise HTTPException(
            status_code=500,
            detail=_error_detail(
                GeometryErrorCode.PIPELINE_FAILED,
                client_message,
            ),
        ) from exc
    finally:
        for upload in all_uploads:
            await upload.close()


@app.get(
    "/api/v1/pipeline/jobs/{job_id}",
    response_model=PipelineJobResult,
    responses={
        400: {"description": "Invalid job identifier"},
        404: {"description": "Pipeline job not found or expired"},
    },
)
async def get_pipeline_job(
    job_id: str,
    job_manager: PipelineJobManager = Depends(get_pipeline_job_manager),
) -> PipelineJobResult:
    if not JOB_ID_PATTERN.fullmatch(job_id):
        raise HTTPException(
            status_code=400,
            detail="job_id contains unsupported characters",
        )
    job = await job_manager.get(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail="pipeline job not found or expired",
        )
    return job


@app.post(
    "/api/v1/ar/bake-configured-asset",
    response_model=BakedAssetResponse,
    responses={
        400: {"description": "Invalid material override"},
        404: {"description": "Source model manifest not found"},
        422: {"description": "Configured asset failed validation"},
        500: {"description": "Configured asset could not be published"},
    },
)
async def bake_configured_asset(
    payload: BakeConfiguredAssetRequest,
    service: MaterialBakeService = Depends(get_material_bake_service),
    settings: Settings = Depends(get_settings),
) -> BakedAssetResponse:
    try:
        return await service.bake(payload)
    except MaterialBakeError as exc:
        LOGGER.warning(
            "Configured material bake rejected",
            extra={
                "event": "material_bake_rejected",
                "model_id": payload.model_id,
                "error_type": type(exc).__name__,
                "error_message": str(exc)[:500],
            },
        )
        detail = "configured asset could not be published"
        if settings.ENVIRONMENT == "development":
            detail = "{0}: {1}".format(detail, str(exc)[:400])
        raise HTTPException(
            status_code=422,
            detail=_error_detail(
                GeometryErrorCode.AR_BAKE_FAILED,
                detail,
            ),
        ) from exc
    except Exception as exc:
        LOGGER.exception(
            "Configured material bake failed",
            extra={
                "event": "material_bake_failed",
                "model_id": payload.model_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail=_error_detail(
                GeometryErrorCode.AR_BAKE_FAILED,
                "configured asset publishing failed",
            ),
        ) from exc


@app.get(
    "/api/v1/pipeline/manifests/{model_id}",
    response_model=ConfiguratorManifest,
    responses={
        400: {"description": "Invalid model identifier"},
        404: {"description": "Manifest not found"},
    },
)
async def get_pipeline_manifest(
    model_id: str,
    storage_service: StorageService = Depends(get_storage_service),
):
    """Resolve an immutable product manifest by its short public model id."""

    if not MODEL_ID_PATTERN.fullmatch(model_id):
        raise HTTPException(
            status_code=400,
            detail="model_id contains unsupported characters",
        )

    try:
        stored_manifest = await storage_service.download_bytes(
            "manifests/{0}.json".format(model_id)
        )
        manifest_bytes = stored_manifest.data
    except StorageAssetNotFound:
        raise HTTPException(
            status_code=404,
            detail="manifest not found",
        )
    except StorageAssetReadError as exc:
        LOGGER.exception(
            "Stored manifest could not be read",
            extra={
                "event": "manifest_read_failed",
                "model_id": model_id,
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="manifest storage is unavailable",
        ) from exc

    try:
        manifest = ConfiguratorManifest.model_validate_json(manifest_bytes)
    except ValueError as exc:
        LOGGER.exception(
            "Stored manifest failed schema validation",
            extra={
                "event": "manifest_validation_failed",
                "model_id": model_id,
            },
        )
        raise HTTPException(
            status_code=500,
            detail="stored manifest is invalid",
        ) from exc
    if manifest.model_id != model_id:
        raise HTTPException(
            status_code=409,
            detail="stored manifest does not match model_id",
        )
    return manifest


@app.get(
    "/api/v1/products",
    response_model=ProductCatalogResponse,
    responses={503: {"description": "Product storage is unavailable"}},
)
async def list_products(
    limit: int = Query(24, ge=1, le=100),
    storage_service: StorageService = Depends(get_storage_service),
) -> ProductCatalogResponse:
    """List reusable, QA-approved manifests stored by the pipeline."""

    try:
        objects = await storage_service.list_objects("manifests", limit=limit)
    except (StorageAssetReadError, ValueError) as exc:
        LOGGER.exception(
            "Product catalog listing failed",
            extra={
                "event": "product_catalog_list_failed",
                "error_type": type(exc).__name__,
            },
        )
        raise HTTPException(
            status_code=503, detail="product catalog is unavailable"
        ) from exc

    items = []  # type: List[StoredProduct]
    for object_info in objects:
        if not object_info.key.startswith("manifests/"):
            continue
        try:
            asset = await storage_service.download_bytes(object_info.key)
            manifest = ConfiguratorManifest.model_validate_json(asset.data)
        except (StorageAssetNotFound, StorageAssetReadError, ValueError) as exc:
            LOGGER.warning(
                "Skipping invalid stored product manifest",
                extra={
                    "event": "product_catalog_manifest_skipped",
                    "manifest_key": object_info.key,
                    "error_type": type(exc).__name__,
                },
            )
            continue
        if not manifest.qa_passed:
            continue
        items.append(
            StoredProduct(
                manifest=manifest,
                created_at=object_info.last_modified,
                manifest_size_bytes=max(
                    object_info.size, len(asset.data)
                ),
            )
        )
    return ProductCatalogResponse(items=items)


__all__ = [
    "app",
    "get_ar_export_service",
    "get_blender_pipeline",
    "get_geometry_generator",
    "get_media_processor",
    "get_material_bake_service",
    "get_storage_service",
    "list_products",
    "get_pipeline_job_manager",
    "get_pipeline_orchestrator",
    "get_texture_compressor",
]
