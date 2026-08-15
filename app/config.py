"""Environment-backed application configuration."""

from functools import lru_cache
from typing import List, Optional
from urllib.parse import urlsplit, urlunsplit

from pydantic.v1 import (
    BaseSettings,
    Field,
    SecretStr,
    root_validator,
    validator,
)


class Settings(BaseSettings):
    """Validated runtime settings loaded from environment variables or ``.env``."""

    APP_NAME: str = "Furniture WebAR API"
    API_V1_PREFIX: str = "/api/v1"
    ENVIRONMENT: str = "development"
    CORS_ALLOWED_ORIGINS: str = (
        "http://localhost:3000,http://127.0.0.1:3000"
    )

    TRIPO3D_API_KEY: Optional[SecretStr] = None
    TRIPO3D_BASE_URL: str = "https://api.tripo3d.ai/v2/openapi"
    TRIPO3D_MODEL_VERSION: str = "P1-20260311"
    TRIPO3D_FACE_LIMIT: int = Field(default=20000, ge=100, le=150000)
    TRIPO3D_TEXTURE_ENABLED: bool = True
    TRIPO3D_PBR_ENABLED: bool = True
    # P1 supports the extreme texture tier. Keep the source asset at maximum
    # fidelity; the WebAR delivery stage can apply deterministic compression
    # without asking the provider to reconstruct lost surface detail later.
    TRIPO3D_TEXTURE_QUALITY: str = "extreme"
    TRIPO3D_GEOMETRY_QUALITY: str = "standard"
    TRIPO3D_ENABLE_IMAGE_AUTOFIX: bool = True
    TRIPO3D_TEXTURE_ALIGNMENT: str = "original_image"
    TRIPO3D_ORIENTATION: str = "align_image"
    TRIPO3D_AUTO_SIZE: bool = True
    # High-quality production capture uses the native positional Tripo
    # multiview contract. The permissive default keeps legacy/local tests and
    # explicitly requested single-view previews backwards compatible.
    REQUIRE_FOUR_VIEWS: bool = False
    # Provider GLBs already contain view-consistent PBR textures. Replacing
    # those maps with a tile derived from the front photograph destroys the
    # multi-view appearance and must be opt-in, not the default.
    PRESERVE_PROVIDER_PBR: bool = True
    TRIPO3D_POLL_INTERVAL_SECONDS: float = Field(default=2.0, gt=0.0, le=30.0)
    TRIPO3D_MAX_POLL_SECONDS: float = Field(default=180.0, gt=0.0, le=900.0)
    TRIPO3D_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=6)
    TRIPO3D_RETRY_BASE_SECONDS: float = Field(
        default=1.0, gt=0.0, le=30.0
    )
    TRIPO_PROXY_URL: Optional[str] = None

    MESHY_API_KEY: Optional[SecretStr] = None
    MESHY_BASE_URL: str = "https://api.meshy.ai/openapi/v1"
    MESHY_MODEL: str = "latest"
    MESHY_TARGET_POLYCOUNT: int = Field(
        default=40000, ge=30000, le=50000
    )
    MESHY_POLL_INTERVAL_SECONDS: float = Field(
        default=2.0, gt=0.0, le=30.0
    )
    MESHY_MAX_POLL_SECONDS: float = Field(
        default=240.0, gt=0.0, le=900.0
    )

    HUGGINGFACE_API_TOKEN: Optional[SecretStr] = None
    HUGGINGFACE_API_KEY: Optional[SecretStr] = None
    HF_TOKEN: Optional[SecretStr] = None
    HUGGINGFACE_SPACE_ID: str = "stabilityai/TripoSR"
    HUGGINGFACE_FALLBACK_SPACE_IDS: str = "stabilityai/TripoSR"
    HUGGINGFACE_GRADIO_API_NAME: str = "/run_button"
    HUGGINGFACE_GRADIO_TIMEOUT_SECONDS: float = Field(
        default=180.0, gt=0.0, le=900.0
    )
    # Retained for backward-compatible configuration parsing. Geometry
    # generation now uses HUGGINGFACE_SPACE_ID through gradio_client.
    HUGGINGFACE_API_URL: str = (
        "https://router.huggingface.co/hf-inference/models/"
        "stabilityai/stable-fast-3d"
    )

    FALLBACK_TO_MOCK: bool = True
    # Production OAT can require operator-supplied physical dimensions so a
    # successful response can never be mistaken for a 1:1 calibrated asset.
    # Keep the default permissive for backwards-compatible local/API tests.
    REQUIRE_OPERATOR_DIMENSIONS: bool = False
    PIPELINE_JOB_TTL_SECONDS: int = Field(
        default=3600, ge=60, le=86400
    )
    PIPELINE_MAX_RETAINED_JOBS: int = Field(
        default=1000, ge=10, le=100000
    )
    HTTP_CONNECT_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0.0, le=120.0)
    HTTP_REQUEST_TIMEOUT_SECONDS: float = Field(default=120.0, gt=0.0, le=900.0)
    MAX_UPLOAD_BYTES: int = Field(default=10 * 1024 * 1024, gt=0)
    MAX_UPLOAD_SIZE_MB: Optional[float] = Field(default=None, gt=0.0)
    MAX_INPUT_VIEWS: int = Field(default=8, ge=1, le=32)
    MAX_VIDEO_UPLOAD_BYTES: int = Field(
        default=50 * 1024 * 1024, gt=0
    )
    VIDEO_KEYFRAME_COUNT: int = Field(default=4, ge=1, le=16)
    VIDEO_MAX_DECODE_FRAMES: int = Field(default=240, ge=8, le=5000)
    MAX_GENERATED_GLB_BYTES: int = Field(default=100 * 1024 * 1024, gt=0)

    BLENDER_EXECUTABLE_PATH: str = Field(
        default="blender",
        env=["BLENDER_EXECUTABLE_PATH", "BLENDER_PATH"],
    )
    BLENDER_PROCESS_TIMEOUT_SECONDS: float = Field(
        default=30.0, gt=0.0, le=900.0
    )
    MAX_BLENDER_WORKERS: int = Field(default=1, ge=1, le=1)
    BLENDER_WORKER_URL: Optional[str] = None
    BLENDER_WORKER_TOKEN: Optional[SecretStr] = None
    BLENDER_LEG_HEIGHT_RATIO: float = Field(default=0.225, ge=0.20, le=0.25)
    BLENDER_TARGET_TRIANGLES: int = Field(
        default=50_000, ge=1_000, le=149_000
    )
    BLENDER_FALLBACK_ON_MISSING: bool = True
    ENABLE_USDZ_EXPORT: bool = False
    USDZ_PROCESS_TIMEOUT_SECONDS: float = Field(
        default=60.0, gt=0.0, le=900.0
    )
    USDZ_MAX_OUTPUT_BYTES: int = Field(
        default=5 * 1024 * 1024, gt=0
    )
    USDZ_FALLBACK_ON_FAILURE: bool = True
    USDZ_FALLBACK_FIXTURE_PATH: str = (
        "app/fixtures/fallback_sofa.usdz"
    )

    TOKTX_PATH: str = "toktx"
    BASISU_PATH: str = "basisu"
    KTX2_FALLBACK_TO_PNG: bool = True
    KTX2_PROCESS_TIMEOUT_SECONDS: float = Field(
        default=60.0, gt=0.0, le=900.0
    )
    KTX2_MAX_OUTPUT_BYTES: int = Field(default=5 * 1024 * 1024, gt=0)
    KTX2_MAX_SOURCE_PIXELS: int = Field(default=64 * 1024 * 1024, gt=0)
    MAX_TEXTURE_SIZE: int = Field(default=2048, ge=64, le=8192)

    QA_MAX_TRIANGLES: int = Field(default=150_000, gt=0)
    QA_MAX_VERTICES: int = Field(default=300_000, gt=0)
    QA_MAX_TOTAL_BYTES: int = Field(default=5 * 1024 * 1024, gt=0)
    QA_SCALE_TOLERANCE_RATIO: float = Field(
        default=0.05, gt=0.0, le=1.0
    )
    QA_MAX_PAYLOAD_SIZE_MB: Optional[float] = Field(
        default=None, gt=0.0
    )

    STORAGE_BACKEND: str = Field(
        default="auto",
        env=["STORAGE_BACKEND", "STORAGE_PROVIDER"],
    )
    R2_ACCOUNT_ID: Optional[str] = None
    R2_ENDPOINT_URL: Optional[str] = Field(
        default=None,
        env=["S3_ENDPOINT_URL", "S3_ENDPOINT", "R2_ENDPOINT_URL"],
    )
    R2_ACCESS_KEY_ID: Optional[SecretStr] = Field(
        default=None,
        env=["S3_ACCESS_KEY_ID", "S3_ACCESS_KEY", "R2_ACCESS_KEY_ID"],
    )
    R2_SECRET_ACCESS_KEY: Optional[SecretStr] = Field(
        default=None,
        env=["S3_SECRET_ACCESS_KEY", "S3_SECRET_KEY", "R2_SECRET_ACCESS_KEY"],
    )
    R2_BUCKET_NAME: str = Field(
        default="webar-assets",
        env=["S3_BUCKET_NAME", "R2_BUCKET_NAME"],
    )
    R2_PUBLIC_BASE_URL: Optional[str] = Field(
        default=None,
        env=["S3_PUBLIC_BASE_URL", "PUBLIC_CDN_URL", "R2_PUBLIC_BASE_URL"],
    )
    S3_REGION: str = "auto"
    S3_ADDRESSING_STYLE: str = "auto"
    R2_PRESIGNED_URL_EXPIRY_SECONDS: int = Field(
        default=3600, ge=60, le=604800
    )
    STORAGE_FALLBACK_TO_LOCAL: bool = True
    STORAGE_UPLOAD_TIMEOUT_SECONDS: float = Field(
        default=60.0, gt=0.0, le=900.0
    )
    LOCAL_STORAGE_DIR: str = "app/storage"
    LOCAL_STORAGE_BASE_URL: str = Field(
        default="http://localhost:8000/static",
        env=["LOCAL_STORAGE_BASE_URL", "PUBLIC_BASE_URL"],
    )
    AR_BAKE_ALLOWED_ASSET_ORIGINS: str = (
        "http://localhost:3000,http://127.0.0.1:3000"
    )
    AR_BAKE_MAX_TEXTURE_BYTES: int = Field(
        default=8 * 1024 * 1024, gt=0
    )

    @root_validator
    def apply_megabyte_compatibility_settings(cls, values: dict) -> dict:
        upload_size_mb = values.get("MAX_UPLOAD_SIZE_MB")
        if upload_size_mb is not None:
            values["MAX_UPLOAD_BYTES"] = int(
                float(upload_size_mb) * 1024 * 1024
            )
        qa_size_mb = values.get("QA_MAX_PAYLOAD_SIZE_MB")
        if qa_size_mb is not None:
            values["QA_MAX_TOTAL_BYTES"] = int(
                float(qa_size_mb) * 1024 * 1024
            )
        return values

    @validator("ENVIRONMENT")
    def validate_environment(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ("development", "test", "production"):
            raise ValueError(
                "ENVIRONMENT must be development, test, or production"
            )
        return normalized

    @validator("STORAGE_BACKEND")
    def validate_storage_backend(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ("auto", "local", "r2", "s3"):
            raise ValueError(
                "STORAGE_BACKEND must be auto, local, s3, or r2"
            )
        return normalized

    @validator("CORS_ALLOWED_ORIGINS")
    def validate_cors_origins(cls, value: str) -> str:
        origins = [
            origin.strip().rstrip("/")
            for origin in value.split(",")
            if origin.strip()
        ]
        if not origins:
            raise ValueError(
                "CORS_ALLOWED_ORIGINS must contain at least one origin"
            )
        for origin in origins:
            if not origin.startswith(("https://", "http://")):
                raise ValueError(
                    "CORS origins must use HTTP or HTTPS"
                )
            if "*" in origin:
                raise ValueError(
                    "wildcard CORS origins are not permitted"
                )
        return ",".join(dict.fromkeys(origins))

    @property
    def cors_allowed_origins(self) -> List[str]:
        return self.CORS_ALLOWED_ORIGINS.split(",")

    @property
    def ar_bake_allowed_asset_origins(self) -> List[str]:
        candidates = [
            origin.strip().rstrip("/")
            for origin in self.AR_BAKE_ALLOWED_ASSET_ORIGINS.split(",")
            if origin.strip()
        ]
        candidates.extend(
            origin.strip().rstrip("/")
            for origin in self.cors_allowed_origins
            if origin.strip()
        )
        for configured_url in (
            self.LOCAL_STORAGE_BASE_URL,
            self.R2_PUBLIC_BASE_URL,
        ):
            if configured_url:
                parsed = urlsplit(configured_url)
                candidates.append(
                    "{0}://{1}".format(parsed.scheme, parsed.netloc)
                )
        return list(dict.fromkeys(candidates))

    @property
    def huggingface_space_ids(self) -> List[str]:
        """Return primary and fallback Spaces in deterministic priority order."""

        candidates = [self.HUGGINGFACE_SPACE_ID]
        candidates.extend(
            item.strip()
            for item in self.HUGGINGFACE_FALLBACK_SPACE_IDS.split(",")
            if item.strip()
        )
        return list(dict.fromkeys(candidates))

    @validator(
        "TRIPO3D_BASE_URL",
        "MESHY_BASE_URL",
        "HUGGINGFACE_API_URL",
    )
    def validate_http_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        if not normalized.startswith(("https://", "http://")):
            raise ValueError("provider URL must use HTTP or HTTPS")
        return normalized

    @validator("R2_BUCKET_NAME")
    def validate_bucket_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("R2_BUCKET_NAME must not be empty")
        return normalized

    @validator("S3_REGION")
    def validate_s3_region(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("S3_REGION must not be empty")
        return normalized

    @validator("S3_ADDRESSING_STYLE")
    def validate_s3_addressing_style(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ("auto", "path", "virtual"):
            raise ValueError(
                "S3_ADDRESSING_STYLE must be auto, path, or virtual"
            )
        return normalized

    @validator("HUGGINGFACE_SPACE_ID")
    def validate_huggingface_space_id(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        if not normalized:
            raise ValueError("HUGGINGFACE_SPACE_ID must not be empty")
        return normalized

    @validator("HUGGINGFACE_FALLBACK_SPACE_IDS")
    def validate_huggingface_fallback_space_ids(cls, value: str) -> str:
        normalized = ",".join(
            dict.fromkeys(
                item.strip().rstrip("/")
                for item in value.split(",")
                if item.strip()
            )
        )
        return normalized

    @validator("MESHY_MODEL")
    def validate_meshy_model(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("MESHY_MODEL must not be empty")
        return normalized

    @validator("TRIPO3D_TEXTURE_QUALITY")
    def validate_tripo_texture_quality(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ("standard", "detailed", "extreme"):
            raise ValueError(
                "TRIPO3D_TEXTURE_QUALITY must be standard, detailed, or extreme"
            )
        return normalized

    @validator("TRIPO3D_TEXTURE_ALIGNMENT")
    def validate_tripo_texture_alignment(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ("original_image", "geometry"):
            raise ValueError(
                "TRIPO3D_TEXTURE_ALIGNMENT must be original_image or geometry"
            )
        return normalized

    @validator("TRIPO3D_ORIENTATION")
    def validate_tripo_orientation(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in ("default", "align_image"):
            raise ValueError(
                "TRIPO3D_ORIENTATION must be default or align_image"
            )
        return normalized

    @validator("AR_BAKE_ALLOWED_ASSET_ORIGINS")
    def validate_ar_bake_allowed_origins(cls, value: str) -> str:
        origins = [
            origin.strip().rstrip("/")
            for origin in value.split(",")
            if origin.strip()
        ]
        for origin in origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.netloc
                or parsed.path not in ("", "/")
                or parsed.username
                or parsed.password
            ):
                raise ValueError(
                    "AR bake origins must be HTTP(S) origins without paths"
                )
        return ",".join(dict.fromkeys(origins))

    @validator("HUGGINGFACE_GRADIO_API_NAME")
    def validate_huggingface_gradio_api_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(
                "HUGGINGFACE_GRADIO_API_NAME must not be empty"
            )
        if not normalized.startswith("/"):
            normalized = "/{0}".format(normalized)
        return normalized

    @validator("R2_ENDPOINT_URL", "R2_PUBLIC_BASE_URL")
    def validate_optional_storage_url(
        cls, value: Optional[str]
    ) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip().rstrip("/")
        if not normalized:
            return None
        if not normalized.startswith(("https://", "http://")):
            raise ValueError("storage URL must use HTTP or HTTPS")
        return normalized

    @validator("BLENDER_WORKER_URL")
    def validate_optional_blender_worker_url(
        cls, value: Optional[str]
    ) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip().rstrip("/")
        if not normalized:
            return None
        parsed = urlsplit(normalized)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "BLENDER_WORKER_URL must be an HTTP(S) service URL"
            )
        return normalized

    @validator("TRIPO_PROXY_URL")
    def validate_optional_tripo_proxy_url(
        cls, value: Optional[str]
    ) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        parsed = urlsplit(normalized)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "TRIPO_PROXY_URL must be an HTTP(S) proxy URL without a path"
            )
        return normalized

    @validator("LOCAL_STORAGE_BASE_URL")
    def validate_local_storage_base_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        if not normalized.startswith(("https://", "http://")):
            raise ValueError("LOCAL_STORAGE_BASE_URL must use HTTP or HTTPS")
        parsed = urlsplit(normalized)
        if (
            not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "LOCAL_STORAGE_BASE_URL must be a public HTTP(S) base URL"
            )
        path = parsed.path.rstrip("/") or "/static"
        return urlunsplit(
            (parsed.scheme, parsed.netloc, path, "", "")
        )

    @validator("LOCAL_STORAGE_DIR", "USDZ_FALLBACK_FIXTURE_PATH")
    def validate_local_storage_directory(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("LOCAL_STORAGE_DIR must not be empty")
        return normalized

    @validator("BLENDER_EXECUTABLE_PATH", "TOKTX_PATH", "BASISU_PATH")
    def validate_executable_path(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("executable path must not be empty")
        return normalized

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False
        extra = "ignore"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return one immutable-by-convention settings instance per process."""

    return Settings()


__all__ = ["Settings", "get_settings"]
