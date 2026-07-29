"""Async Meshy image and multi-image 3D generation adapter."""

import asyncio
import base64
import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence
from urllib.parse import urlparse

import httpx

from app.config import Settings


LOGGER = logging.getLogger(__name__)
MESHY_PROVIDER = "meshy"
FINAL_FAILURE_STATUSES = {
    "FAILED",
    "CANCELED",
    "CANCELLED",
    "EXPIRED",
}


class MeshyProviderError(RuntimeError):
    """A safe Meshy request or result validation failure."""


@dataclass(frozen=True)
class MeshyGenerationResult:
    glb_bytes: bytes
    usdz_bytes: Optional[bytes]
    task_id: str


class MeshyAdapter:
    """Generate mobile-ready PBR GLB/USDZ assets through Meshy 6."""

    def __init__(
        self,
        api_key: str,
        settings: Optional[Settings] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        normalized_key = str(api_key).strip()
        if not normalized_key:
            raise ValueError("Meshy API key must not be empty")
        self.api_key = normalized_key
        self.settings = settings or Settings()
        self._owns_http_client = http_client is None
        self._http_client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
                read=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
                write=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
                pool=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
            ),
            follow_redirects=True,
            headers={"User-Agent": "Furniture-WebAR-Meshy/1.0"},
        )

    async def aclose(self) -> None:
        if self._owns_http_client:
            await self._http_client.aclose()

    @staticmethod
    def _image_media_type(image_bytes: bytes) -> str:
        if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if image_bytes.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if (
            len(image_bytes) >= 12
            and image_bytes[:4] == b"RIFF"
            and image_bytes[8:12] == b"WEBP"
        ):
            return "image/webp"
        raise ValueError("Meshy input must be PNG, JPEG, or WebP bytes")

    @classmethod
    def _data_uri(cls, image_bytes: bytes) -> str:
        media_type = cls._image_media_type(image_bytes)
        return "data:{0};base64,{1}".format(
            media_type,
            base64.b64encode(image_bytes).decode("ascii"),
        )

    @staticmethod
    def _safe_error(response: httpx.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return response.reason_phrase[:120] or "provider request failed"
        if isinstance(payload, dict):
            message = (
                payload.get("message")
                or payload.get("error")
                or payload.get("detail")
            )
            if message:
                return str(message)[:300]
        return "provider request failed"

    async def _request_json(
        self, method: str, url: str, **kwargs: Any
    ) -> Dict[str, Any]:
        try:
            response = await self._http_client.request(
                method,
                url,
                headers={
                    "Authorization": "Bearer {0}".format(self.api_key),
                    "Accept": "application/json",
                },
                **kwargs
            )
        except httpx.TimeoutException as exc:
            raise MeshyProviderError("Meshy request timed out") from exc
        except httpx.HTTPError as exc:
            raise MeshyProviderError(
                "Meshy transport failed: {0}".format(type(exc).__name__)
            ) from exc
        if not response.is_success:
            raise MeshyProviderError(
                "Meshy returned HTTP {0}: {1}".format(
                    response.status_code, self._safe_error(response)
                )
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise MeshyProviderError(
                "Meshy returned invalid JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise MeshyProviderError("Meshy response must be an object")
        return payload

    @staticmethod
    def _asset_url(model_urls: Any, name: str) -> Optional[str]:
        if not isinstance(model_urls, dict):
            return None
        value = model_urls.get(name)
        if not isinstance(value, str) or not value.strip():
            return None
        parsed = urlparse(value.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise MeshyProviderError(
                "Meshy returned an invalid {0} URL".format(name)
            )
        return value.strip()

    async def _download(
        self, url: str, maximum_bytes: int, magic: bytes, asset_name: str
    ) -> bytes:
        try:
            response = await self._http_client.get(
                url, headers={"Accept": "application/octet-stream"}
            )
        except httpx.TimeoutException as exc:
            raise MeshyProviderError(
                "Meshy {0} download timed out".format(asset_name)
            ) from exc
        except httpx.HTTPError as exc:
            raise MeshyProviderError(
                "Meshy {0} download failed: {1}".format(
                    asset_name, type(exc).__name__
                )
            ) from exc
        if not response.is_success:
            raise MeshyProviderError(
                "Meshy {0} download returned HTTP {1}".format(
                    asset_name, response.status_code
                )
            )
        declared_size = int(response.headers.get("content-length") or 0)
        if declared_size > maximum_bytes:
            raise MeshyProviderError(
                "Meshy {0} exceeds the configured size limit".format(
                    asset_name
                )
            )
        data = bytes(response.content)
        if not data.startswith(magic) or len(data) > maximum_bytes:
            raise MeshyProviderError(
                "Meshy returned an invalid or oversized {0}".format(
                    asset_name
                )
            )
        return data

    async def generate_from_images(
        self, source_images: Sequence[bytes]
    ) -> MeshyGenerationResult:
        if not isinstance(source_images, (list, tuple)):
            raise TypeError("source_images must be a list or tuple")
        if not source_images:
            raise ValueError("source_images must not be empty")
        selected_images = list(source_images[:4])
        if len(source_images) > 4:
            LOGGER.info(
                "Meshy input views bounded to four",
                extra={
                    "event": "meshy_views_bounded",
                    "submitted_views": len(source_images),
                },
            )
        image_uris = [
            self._data_uri(image_bytes) for image_bytes in selected_images
        ]
        is_multiview = len(image_uris) > 1
        endpoint_name = (
            "multi-image-to-3d" if is_multiview else "image-to-3d"
        )
        payload = {
            "ai_model": self.settings.MESHY_MODEL,
            "should_texture": True,
            "enable_pbr": True,
            "should_remesh": True,
            "topology": "triangle",
            "target_polycount": self.settings.MESHY_TARGET_POLYCOUNT,
            "target_formats": ["glb", "usdz"],
            "remove_lighting": True,
        }  # type: Dict[str, Any]
        if is_multiview:
            payload["image_urls"] = image_uris
        else:
            payload["image_url"] = image_uris[0]

        endpoint = "{0}/{1}".format(
            self.settings.MESHY_BASE_URL, endpoint_name
        )
        created = await self._request_json(
            "POST",
            endpoint,
            json=payload,
        )
        task_id = created.get("result")
        if not isinstance(task_id, str) or not task_id.strip():
            raise MeshyProviderError(
                "Meshy create response is missing task id"
            )
        task_id = task_id.strip()
        deadline = (
            asyncio.get_running_loop().time()
            + self.settings.MESHY_MAX_POLL_SECONDS
        )
        model_urls = None
        while True:
            task = await self._request_json(
                "GET", "{0}/{1}".format(endpoint, task_id)
            )
            status = str(task.get("status", "")).strip().upper()
            if status == "SUCCEEDED":
                model_urls = task.get("model_urls")
                break
            if status in FINAL_FAILURE_STATUSES:
                raise MeshyProviderError(
                    "Meshy task ended with status {0}".format(status)
                )
            if status not in ("PENDING", "IN_PROGRESS"):
                raise MeshyProviderError(
                    "Meshy returned unsupported task status {0}".format(
                        status or "<empty>"
                    )
                )
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise MeshyProviderError("Meshy task polling timed out")
            await asyncio.sleep(
                min(
                    self.settings.MESHY_POLL_INTERVAL_SECONDS,
                    remaining,
                )
            )

        glb_url = self._asset_url(model_urls, "glb")
        if glb_url is None:
            raise MeshyProviderError(
                "Meshy task result is missing GLB output"
            )
        usdz_url = self._asset_url(model_urls, "usdz")
        glb_task = self._download(
            glb_url,
            self.settings.MAX_GENERATED_GLB_BYTES,
            b"glTF",
            "GLB",
        )
        if usdz_url is None:
            glb_bytes = await glb_task
            usdz_bytes = None
        else:
            glb_bytes, usdz_bytes = await asyncio.gather(
                glb_task,
                self._download(
                    usdz_url,
                    self.settings.USDZ_MAX_OUTPUT_BYTES,
                    b"PK",
                    "USDZ",
                ),
            )
        return MeshyGenerationResult(
            glb_bytes=glb_bytes,
            usdz_bytes=usdz_bytes,
            task_id=task_id,
        )


__all__ = [
    "MESHY_PROVIDER",
    "MeshyAdapter",
    "MeshyGenerationResult",
    "MeshyProviderError",
]
