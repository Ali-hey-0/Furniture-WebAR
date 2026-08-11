"""Asynchronous S3-compatible storage with a safe local-disk fallback."""

import asyncio
import logging
import os
import re
import tempfile
import threading
import mimetypes
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from app.config import Settings


try:
    import boto3
    from botocore.config import Config as BotocoreConfig
except ImportError:  # pragma: no cover - exercised on minimal deployments.
    boto3 = None  # type: ignore
    BotocoreConfig = None  # type: ignore


LOGGER = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONTENT_TYPE_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/"
    r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)
SAFE_KEY_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
WINDOWS_RESERVED_NAMES = frozenset(
    (
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
    )
)


class StorageUploadError(RuntimeError):
    """Raised when neither object storage nor local disk can persist an asset."""


class StorageAssetNotFound(FileNotFoundError):
    """Raised when an immutable asset key is not present in storage."""


class StorageAssetReadError(RuntimeError):
    """Raised when an asset cannot be read from either storage backend."""


@dataclass(frozen=True)
class StorageAsset:
    """Bytes and HTTP metadata needed by the internal asset proxy."""

    data: bytes
    content_type: str
    status_code: int = 200
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    content_range: Optional[str] = None
    total_length: Optional[int] = None


@dataclass(frozen=True)
class StorageObject:
    """Safe metadata for one object returned by a bounded storage listing."""

    key: str
    last_modified: str
    size: int


class StorageService:
    """Persist immutable pipeline artifacts without blocking the event loop."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        s3_client: Optional[Any] = None,
        s3_client_factory: Optional[Any] = None,
        botocore_config_factory: Optional[Any] = None,
        local_storage_dir: Optional[Path] = None,
        local_base_url: Optional[str] = None,
    ) -> None:
        self.settings = settings or Settings()
        self.local_storage_dir = self.resolve_local_storage_dir(
            local_storage_dir
            if local_storage_dir is not None
            else Path(self.settings.LOCAL_STORAGE_DIR)
        )
        configured_local_url = (
            local_base_url
            if local_base_url is not None
            else self.settings.LOCAL_STORAGE_BASE_URL
        )
        if not isinstance(configured_local_url, str):
            raise TypeError("local_base_url must be a string")
        self.local_base_url = configured_local_url.strip().rstrip("/")
        if not self.local_base_url.startswith(("http://", "https://")):
            raise ValueError("local_base_url must be an HTTP(S) URL")

        self.endpoint_url = self._resolve_endpoint_url()
        self._access_key_id = self._secret_value(
            self.settings.R2_ACCESS_KEY_ID
        )
        self._secret_access_key = self._secret_value(
            self.settings.R2_SECRET_ACCESS_KEY
        )
        self._s3_client = s3_client
        self._s3_client_factory = s3_client_factory
        self._botocore_config_factory = botocore_config_factory
        self._client_lock = threading.Lock()

    @staticmethod
    def resolve_local_storage_dir(path: Path) -> Path:
        """Resolve configured local storage relative to the project root."""

        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = PROJECT_ROOT / candidate
        return candidate.resolve()

    @staticmethod
    def _secret_value(secret: Any) -> Optional[str]:
        if secret is None:
            return None
        if hasattr(secret, "get_secret_value"):
            value = str(secret.get_secret_value()).strip()
        else:
            value = str(secret).strip()
        return value or None

    def _resolve_endpoint_url(self) -> Optional[str]:
        if self.settings.R2_ENDPOINT_URL:
            return self.settings.R2_ENDPOINT_URL.rstrip("/")
        account_id = (self.settings.R2_ACCOUNT_ID or "").strip()
        if account_id:
            return "https://{0}.r2.cloudflarestorage.com".format(
                account_id
            )
        return None

    @property
    def r2_configured(self) -> bool:
        """Return whether all values required for S3-compatible storage exist.

        The legacy property name is retained for backwards compatibility.
        """

        if self.settings.STORAGE_BACKEND == "local":
            return False
        return bool(
            self.endpoint_url
            and self._access_key_id
            and self._secret_access_key
            and self.settings.R2_BUCKET_NAME
        )

    @staticmethod
    def _validate_destination_key(destination_key: str) -> str:
        if not isinstance(destination_key, str):
            raise TypeError("destination_key must be a string")
        normalized = destination_key.strip().replace("\\", "/")
        if not normalized or len(normalized) > 1024:
            raise ValueError(
                "destination_key must contain between 1 and 1024 characters"
            )
        key_path = PurePosixPath(normalized)
        if key_path.is_absolute():
            raise ValueError("destination_key must be relative")
        segments = key_path.parts
        if not segments or any(
            segment in ("", ".", "..") for segment in segments
        ):
            raise ValueError("destination_key contains an unsafe path segment")
        for segment in segments:
            if not SAFE_KEY_SEGMENT_PATTERN.fullmatch(segment):
                raise ValueError(
                    "destination_key contains unsupported characters"
                )
            stem = segment.split(".", 1)[0].upper()
            if stem in WINDOWS_RESERVED_NAMES:
                raise ValueError(
                    "destination_key contains a reserved file name"
                )
        return "/".join(segments)

    @staticmethod
    def _validate_content_type(content_type: str) -> str:
        if not isinstance(content_type, str):
            raise TypeError("content_type must be a string")
        normalized = content_type.strip().lower()
        if not CONTENT_TYPE_PATTERN.fullmatch(normalized):
            raise ValueError("content_type must be a valid MIME type")
        return normalized

    def _create_s3_client(self) -> Any:
        if self._s3_client is not None:
            return self._s3_client
        with self._client_lock:
            if self._s3_client is not None:
                return self._s3_client
            client_factory = self._s3_client_factory
            if client_factory is None and boto3 is not None:
                client_factory = boto3.client
            if client_factory is None:
                raise StorageUploadError(
                    "boto3 is unavailable for configured object storage"
                )
            if not self.r2_configured:
                raise StorageUploadError(
                    "S3-compatible credentials are incomplete"
                )
            client_kwargs = {
                "service_name": "s3",
                "endpoint_url": self.endpoint_url,
                "aws_access_key_id": self._access_key_id,
                "aws_secret_access_key": self._secret_access_key,
                "region_name": self.settings.S3_REGION,
            }
            config_factory = (
                self._botocore_config_factory
                if self._botocore_config_factory is not None
                else BotocoreConfig
            )
            if config_factory is not None:
                client_kwargs["config"] = config_factory(
                    signature_version="s3v4",
                    s3={
                        "addressing_style": (
                            self.settings.S3_ADDRESSING_STYLE
                        )
                    },
                    retries={
                        "max_attempts": 3,
                        "mode": "standard",
                    },
                    connect_timeout=min(
                        10.0,
                        self.settings.STORAGE_UPLOAD_TIMEOUT_SECONDS,
                    ),
                    read_timeout=self.settings.STORAGE_UPLOAD_TIMEOUT_SECONDS,
                )
            self._s3_client = client_factory(**client_kwargs)
            return self._s3_client

    @staticmethod
    def _validate_prefix(prefix: str) -> str:
        if not isinstance(prefix, str):
            raise TypeError("prefix must be a string")
        normalized = prefix.strip().replace("\\", "/").strip("/")
        if not normalized:
            raise ValueError("prefix must not be empty")
        # Reuse the destination-key policy so listing can never escape the
        # application-owned namespace.
        StorageService._validate_destination_key(normalized)
        return "{0}/".format(normalized)

    def _list_s3_sync(self, prefix: str, limit: int) -> List[StorageObject]:
        client = self._create_s3_client()
        response = client.list_objects_v2(
            Bucket=self.settings.R2_BUCKET_NAME,
            Prefix=prefix,
            MaxKeys=limit,
        )
        objects = []  # type: List[StorageObject]
        for item in response.get("Contents", []):
            key = item.get("Key")
            if not isinstance(key, str) or not key.startswith(prefix):
                continue
            # Reject unexpected provider keys before returning them to an API.
            try:
                normalized_key = self._validate_destination_key(key)
            except (TypeError, ValueError):
                continue
            modified = item.get("LastModified")
            if isinstance(modified, datetime):
                if modified.tzinfo is None:
                    modified = modified.replace(tzinfo=timezone.utc)
                modified_text = modified.isoformat()
            else:
                modified_text = datetime.now(timezone.utc).isoformat()
            try:
                object_size = max(0, int(item.get("Size", 0)))
            except (TypeError, ValueError):
                object_size = 0
            objects.append(
                StorageObject(
                    key=normalized_key,
                    last_modified=modified_text,
                    size=object_size,
                )
            )
        return sorted(
            objects, key=lambda item: item.last_modified, reverse=True
        )[:limit]

    def _list_local_sync(self, prefix: str, limit: int) -> List[StorageObject]:
        base_directory = self.local_storage_dir.resolve()
        prefix_path = base_directory.joinpath(
            *PurePosixPath(prefix.rstrip("/")).parts
        )
        try:
            resolved_prefix = prefix_path.resolve(strict=True)
            resolved_prefix.relative_to(base_directory)
        except (FileNotFoundError, ValueError):
            return []
        if not resolved_prefix.is_dir() or resolved_prefix.is_symlink():
            return []

        objects = []  # type: List[StorageObject]
        try:
            paths = list(resolved_prefix.glob("*.json"))
        except OSError as exc:
            raise StorageAssetReadError(
                "local object listing failed: {0}".format(type(exc).__name__)
            ) from exc
        for path in paths:
            try:
                resolved = path.resolve(strict=True)
                resolved.relative_to(base_directory)
                if resolved.is_symlink() or not resolved.is_file():
                    continue
                stat = resolved.stat()
                relative_key = resolved.relative_to(base_directory).as_posix()
                normalized_key = self._validate_destination_key(relative_key)
            except (FileNotFoundError, OSError, ValueError):
                continue
            objects.append(
                StorageObject(
                    key=normalized_key,
                    last_modified=datetime.fromtimestamp(
                        stat.st_mtime, tz=timezone.utc
                    ).isoformat(),
                    size=max(0, int(stat.st_size)),
                )
            )
        return sorted(
            objects, key=lambda item: item.last_modified, reverse=True
        )[:limit]

    async def list_objects(
        self, prefix: str, limit: int = 24
    ) -> List[StorageObject]:
        """Return a bounded newest-first object list from S3 or local disk."""

        normalized_prefix = self._validate_prefix(prefix)
        if not isinstance(limit, int) or limit < 1 or limit > 100:
            raise ValueError("limit must be between 1 and 100")
        loop = asyncio.get_running_loop()
        if self.r2_configured:
            try:
                return await asyncio.wait_for(
                    loop.run_in_executor(
                        None, self._list_s3_sync, normalized_prefix, limit
                    ),
                    timeout=self.settings.STORAGE_UPLOAD_TIMEOUT_SECONDS,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "S3 object listing failed; trying local fallback",
                    extra={
                        "event": "object_storage_list_fallback",
                        "prefix": normalized_prefix,
                        "error_type": type(exc).__name__,
                        "error_message": str(exc),
                    },
                )
                if not self.settings.STORAGE_FALLBACK_TO_LOCAL:
                    raise StorageAssetReadError(str(exc)) from exc
        return await asyncio.wait_for(
            loop.run_in_executor(
                None, self._list_local_sync, normalized_prefix, limit
            ),
            timeout=self.settings.STORAGE_UPLOAD_TIMEOUT_SECONDS,
        )

    def _remote_url(self, client: Any, destination_key: str) -> str:
        encoded_key = quote(destination_key, safe="/")
        if self.settings.R2_PUBLIC_BASE_URL:
            return "{0}/{1}".format(
                self.settings.R2_PUBLIC_BASE_URL.rstrip("/"),
                encoded_key,
            )
        generate_presigned_url = getattr(
            client, "generate_presigned_url", None
        )
        if callable(generate_presigned_url):
            generated_url = generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.settings.R2_BUCKET_NAME,
                    "Key": destination_key,
                },
                ExpiresIn=self.settings.R2_PRESIGNED_URL_EXPIRY_SECONDS,
            )
            if isinstance(generated_url, str) and generated_url.startswith(
                ("http://", "https://")
            ):
                return generated_url
        return "{0}/{1}/{2}".format(
            str(self.endpoint_url).rstrip("/"),
            quote(self.settings.R2_BUCKET_NAME, safe=""),
            encoded_key,
        )

    def _upload_r2_sync(
        self, data: bytes, destination_key: str, content_type: str
    ) -> str:
        client = self._create_s3_client()
        client.put_object(
            Bucket=self.settings.R2_BUCKET_NAME,
            Key=destination_key,
            Body=data,
            ContentLength=len(data),
            ContentType=content_type,
            CacheControl="public, max-age=31536000, immutable",
        )
        return self._remote_url(client, destination_key)

    def _write_local_sync(
        self, data: bytes, destination_key: str
    ) -> Path:
        base_directory = self.local_storage_dir
        base_directory.mkdir(parents=True, exist_ok=True)
        resolved_base = base_directory.resolve()

        key_parts = PurePosixPath(destination_key).parts
        parent_directory = resolved_base.joinpath(*key_parts[:-1])
        parent_directory.mkdir(parents=True, exist_ok=True)
        resolved_parent = parent_directory.resolve()
        try:
            resolved_parent.relative_to(resolved_base)
        except ValueError as exc:
            raise StorageUploadError(
                "local destination escapes the storage directory"
            ) from exc

        destination_path = resolved_parent / key_parts[-1]
        if destination_path.is_symlink():
            raise StorageUploadError(
                "local destination must not be a symbolic link"
            )

        temporary_path = None  # type: Optional[Path]
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=".upload-",
                suffix=".tmp",
                dir=str(resolved_parent),
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                temporary_file.write(data)
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.replace(str(temporary_path), str(destination_path))
        except OSError as exc:
            if temporary_path is not None:
                try:
                    temporary_path.unlink()
                except OSError:
                    pass
            raise StorageUploadError(
                "failed to persist local asset: {0}".format(
                    type(exc).__name__
                )
            ) from exc
        return destination_path

    async def _upload_local(
        self, data: bytes, destination_key: str
    ) -> str:
        event_loop = asyncio.get_running_loop()
        try:
            await asyncio.wait_for(
                event_loop.run_in_executor(
                    None,
                    self._write_local_sync,
                    data,
                    destination_key,
                ),
                timeout=self.settings.STORAGE_UPLOAD_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise StorageUploadError(
                "local storage write exceeded the configured timeout"
            ) from exc
        return "{0}/{1}".format(
            self.local_base_url,
            quote(destination_key, safe="/"),
        )

    async def upload_bytes(
        self, data: bytes, destination_key: str, content_type: str
    ) -> str:
        """Upload bytes to R2 or atomically save them beneath local storage."""

        if not isinstance(data, bytes):
            raise TypeError("data must be bytes")
        if not data:
            raise ValueError("data must not be empty")
        normalized_key = self._validate_destination_key(destination_key)
        normalized_content_type = self._validate_content_type(content_type)

        if self.r2_configured:
            event_loop = asyncio.get_running_loop()
            try:
                remote_url = await asyncio.wait_for(
                    event_loop.run_in_executor(
                        None,
                        self._upload_r2_sync,
                        data,
                        normalized_key,
                        normalized_content_type,
                    ),
                    timeout=self.settings.STORAGE_UPLOAD_TIMEOUT_SECONDS,
                )
                LOGGER.info(
                    "Asset uploaded to S3-compatible storage",
                    extra={
                        "event": "object_storage_asset_uploaded",
                        "destination_key": normalized_key,
                        "content_type": normalized_content_type,
                        "byte_length": len(data),
                    },
                )
                return remote_url
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self.settings.STORAGE_FALLBACK_TO_LOCAL:
                    raise StorageUploadError(
                        "Object storage upload failed: {0}".format(
                            type(exc).__name__
                        )
                    ) from exc
                LOGGER.warning(
                    "Object storage upload failed; using local fallback",
                    extra={
                        "event": "object_storage_local_fallback",
                        "destination_key": normalized_key,
                        "error_type": type(exc).__name__,
                        "error_message": str(exc),
                    },
                )
        else:
            if self.settings.STORAGE_BACKEND == "local":
                LOGGER.debug(
                    "Local storage backend selected",
                    extra={
                        "event": "local_storage_selected",
                        "destination_key": normalized_key,
                    },
                )
            else:
                LOGGER.warning(
                    "S3-compatible credentials are incomplete; using local fallback",
                    extra={
                        "event": "object_storage_not_configured",
                        "destination_key": normalized_key,
                    },
                )

        local_url = await self._upload_local(data, normalized_key)
        LOGGER.info(
            "Asset persisted to local storage",
            extra={
                "event": "local_asset_persisted",
                "destination_key": normalized_key,
                "content_type": normalized_content_type,
                "byte_length": len(data),
            },
        )
        return local_url

    @staticmethod
    def _content_type_for_key(destination_key: str) -> str:
        """Resolve a safe MIME type for local objects and S3 fallbacks."""

        extension = Path(destination_key).suffix.lower()
        known_types = {
            ".glb": "model/gltf-binary",
            ".gltf": "model/gltf+json",
            ".usdz": "model/vnd.usdz+zip",
            ".ktx2": "image/ktx2",
            ".json": "application/json",
        }
        return known_types.get(extension) or mimetypes.guess_type(
            destination_key
        )[0] or "application/octet-stream"

    @staticmethod
    def _parse_range(
        range_header: Optional[str], total_length: int
    ) -> Optional[Tuple[int, int]]:
        """Parse a single RFC 7233 byte range without accepting unsafe input."""

        if not range_header:
            return None
        if total_length <= 0 or not range_header.startswith("bytes="):
            raise ValueError("unsupported Range header")
        value = range_header[6:].split(",", 1)[0].strip()
        if "-" not in value:
            raise ValueError("unsupported Range header")
        start_text, end_text = value.split("-", 1)
        try:
            if not start_text:
                suffix_length = int(end_text)
                if suffix_length <= 0:
                    raise ValueError
                start = max(0, total_length - suffix_length)
                end = total_length - 1
            else:
                start = int(start_text)
                end = int(end_text) if end_text else total_length - 1
                if start < 0 or end < start:
                    raise ValueError
                start = min(start, total_length - 1)
                end = min(end, total_length - 1)
        except (TypeError, ValueError) as exc:
            raise ValueError("unsupported Range header") from exc
        return start, end

    def _read_s3_sync(
        self, destination_key: str, range_header: Optional[str]
    ) -> StorageAsset:
        client = self._create_s3_client()
        request: Dict[str, str] = {
            "Bucket": self.settings.R2_BUCKET_NAME,
            "Key": destination_key,
        }
        if range_header:
            request["Range"] = range_header
        try:
            response = client.get_object(**request)
            body = response["Body"].read()
        except Exception as exc:
            error_code = getattr(
                getattr(exc, "response", None), "get", lambda _key, _default=None: None
            )("Error", {})
            if isinstance(error_code, dict) and error_code.get("Code") in (
                "NoSuchKey",
                "NotFound",
            ):
                raise StorageAssetNotFound(destination_key) from exc
            raise StorageAssetReadError(
                "S3 object read failed: {0}".format(type(exc).__name__)
            ) from exc
        content_length = int(response.get("ContentLength", len(body)))
        content_range = response.get("ContentRange")
        status_code = 206 if content_range else 200
        return StorageAsset(
            data=body,
            content_type=str(
                response.get("ContentType")
                or self._content_type_for_key(destination_key)
            ),
            status_code=status_code,
            etag=response.get("ETag"),
            last_modified=(
                response.get("LastModified").strftime("%a, %d %b %Y %H:%M:%S GMT")
                if response.get("LastModified") is not None
                and hasattr(response.get("LastModified"), "strftime")
                else None
            ),
            content_range=content_range,
            total_length=content_length,
        )

    def _read_local_sync(
        self, destination_key: str, range_header: Optional[str]
    ) -> StorageAsset:
        base_directory = self.local_storage_dir.resolve()
        path = base_directory.joinpath(*PurePosixPath(destination_key).parts)
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(base_directory)
            if resolved.is_symlink() or not resolved.is_file():
                raise FileNotFoundError(destination_key)
            data = resolved.read_bytes()
        except FileNotFoundError as exc:
            raise StorageAssetNotFound(destination_key) from exc
        except (OSError, ValueError) as exc:
            raise StorageAssetReadError(
                "local asset read failed: {0}".format(type(exc).__name__)
            ) from exc
        byte_range = self._parse_range(range_header, len(data))
        if byte_range is None:
            return StorageAsset(
                data=data,
                content_type=self._content_type_for_key(destination_key),
                total_length=len(data),
            )
        start, end = byte_range
        return StorageAsset(
            data=data[start : end + 1],
            content_type=self._content_type_for_key(destination_key),
            status_code=206,
            content_range="bytes {0}-{1}/{2}".format(start, end, len(data)),
            total_length=len(data),
        )

    async def download_bytes(
        self,
        destination_key: str,
        range_header: Optional[str] = None,
    ) -> StorageAsset:
        """Read an asset through authenticated S3, falling back to local disk."""

        normalized_key = self._validate_destination_key(destination_key)
        if range_header:
            # Validate before dispatching to an SDK so malformed values become
            # a deterministic 416 response instead of an opaque provider error.
            try:
                self._parse_range(range_header, 1)
            except ValueError:
                raise
        loop = asyncio.get_running_loop()
        if self.r2_configured:
            try:
                return await asyncio.wait_for(
                    loop.run_in_executor(
                        None, self._read_s3_sync, normalized_key, range_header
                    ),
                    timeout=self.settings.STORAGE_UPLOAD_TIMEOUT_SECONDS,
                )
            except StorageAssetNotFound:
                if not self.settings.STORAGE_FALLBACK_TO_LOCAL:
                    raise
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "S3 asset read failed; trying local fallback",
                    extra={
                        "event": "object_storage_read_fallback",
                        "destination_key": normalized_key,
                        "error_type": type(exc).__name__,
                        "error_message": str(exc),
                    },
                )
                if not self.settings.STORAGE_FALLBACK_TO_LOCAL:
                    raise StorageAssetReadError(str(exc)) from exc
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(
                    None, self._read_local_sync, normalized_key, range_header
                ),
                timeout=self.settings.STORAGE_UPLOAD_TIMEOUT_SECONDS,
            )
        except asyncio.CancelledError:
            raise
        except (StorageAssetNotFound, ValueError):
            raise
        except Exception as exc:
            raise StorageAssetReadError(str(exc)) from exc

    async def aclose(self) -> None:
        """Close an initialized boto3 client without blocking the event loop."""

        client = self._s3_client
        close_method = getattr(client, "close", None)
        if callable(close_method):
            await asyncio.get_running_loop().run_in_executor(
                None, close_method
            )
        self._s3_client = None


__all__ = [
    "PROJECT_ROOT",
    "StorageAsset",
    "StorageAssetNotFound",
    "StorageAssetReadError",
    "StorageObject",
    "StorageService",
    "StorageUploadError",
]
