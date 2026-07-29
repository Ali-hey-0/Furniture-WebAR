"""Bounded GLB-to-USDZ export with a validated Quick Look fallback."""

import asyncio
import io
import logging
import os
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Tuple

import httpx

from app.config import Settings
from app.services.geometry_service import validate_glb


LOGGER = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class ARExportError(RuntimeError):
    """Raised when a USDZ package cannot be produced or validated."""


class ARExportTimeoutError(ARExportError):
    """Raised when Blender exceeds the USDZ export deadline."""


@dataclass(frozen=True)
class ARExportResult:
    data: bytes
    fallback_used: bool


def validate_usdz(data: bytes, maximum_bytes: int) -> None:
    if not isinstance(data, bytes):
        raise TypeError("USDZ data must be bytes")
    if not data or len(data) > maximum_bytes:
        raise ValueError("USDZ payload is empty or exceeds its size limit")
    if not data.startswith(b"PK"):
        raise ValueError("USDZ payload is not a ZIP container")
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as archive:
            entries = archive.infolist()
            if not entries:
                raise ValueError("USDZ package contains no files")
            first_name = entries[0].filename.lower()
            if not first_name.endswith((".usd", ".usda", ".usdc")):
                raise ValueError("USDZ root layer must be the first entry")
            for entry in entries:
                if entry.compress_type != zipfile.ZIP_STORED:
                    raise ValueError("USDZ entries must not be compressed")
                path = Path(entry.filename)
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError("USDZ entry path is unsafe")
            if archive.testzip() is not None:
                raise ValueError("USDZ package contains corrupt data")
    except zipfile.BadZipFile as exc:
        raise ValueError("USDZ payload is not a valid ZIP archive") from exc


class ARExportService:
    def __init__(
        self,
        settings: Optional[Settings] = None,
        script_path: Optional[Path] = None,
        fallback_fixture_path: Optional[Path] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.settings = settings or Settings()
        self.script_path = (
            script_path.resolve()
            if script_path is not None
            else PROJECT_ROOT / "app" / "scripts" / "blender_usdz.py"
        )
        configured_fixture = (
            fallback_fixture_path
            if fallback_fixture_path is not None
            else Path(self.settings.USDZ_FALLBACK_FIXTURE_PATH)
        )
        self.fallback_fixture_path = (
            configured_fixture
            if configured_fixture.is_absolute()
            else PROJECT_ROOT / configured_fixture
        ).resolve()
        if not self.script_path.is_file():
            raise ValueError("Blender USDZ script does not exist")
        if not self.fallback_fixture_path.is_file():
            raise ValueError("fallback USDZ fixture does not exist")
        self.worker_url = self.settings.BLENDER_WORKER_URL
        self._worker_token = self._secret_value(
            self.settings.BLENDER_WORKER_TOKEN
        )
        self._worker_semaphore = asyncio.Semaphore(
            self.settings.MAX_BLENDER_WORKERS
        )
        self._owns_http_client = (
            http_client is None and self.worker_url is not None
        )
        if http_client is None and self.worker_url is not None:
            self._http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
                    read=self.settings.USDZ_PROCESS_TIMEOUT_SECONDS + 15.0,
                    write=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
                    pool=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
                ),
                follow_redirects=False,
                limits=httpx.Limits(
                    max_connections=self.settings.MAX_BLENDER_WORKERS,
                    max_keepalive_connections=self.settings.MAX_BLENDER_WORKERS,
                ),
                headers={"User-Agent": "ARCore-USDZ-Client/1.0"},
            )
        else:
            self._http_client = http_client

    @staticmethod
    def _secret_value(secret: Any) -> Optional[str]:
        if secret is None:
            return None
        if hasattr(secret, "get_secret_value"):
            value = str(secret.get_secret_value()).strip()
        else:
            value = str(secret).strip()
        return value or None

    async def aclose(self) -> None:
        """Close the internal worker HTTP pool, when one was created."""

        if self._owns_http_client and self._http_client is not None:
            await self._http_client.aclose()

    def _arguments(
        self, input_path: Path, output_path: Path
    ) -> Tuple[str, ...]:
        return (
            self.settings.BLENDER_EXECUTABLE_PATH,
            "--background",
            "--factory-startup",
            "--disable-autoexec",
            "--python-exit-code",
            "1",
            "--python",
            str(self.script_path),
            "--",
            "--input",
            str(input_path),
            "--output",
            str(output_path),
        )

    def _fallback(self, reason: str) -> ARExportResult:
        data = self.fallback_fixture_path.read_bytes()
        validate_usdz(data, self.settings.USDZ_MAX_OUTPUT_BYTES)
        LOGGER.warning(
            "USDZ export fallback used",
            extra={
                "event": "usdz_export_fallback_used",
                "reason": reason,
                "fallback_bytes": len(data),
            },
        )
        return ARExportResult(data=data, fallback_used=True)

    @staticmethod
    async def _terminate(process: Any) -> None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.communicate(), timeout=5.0)
        except asyncio.TimeoutError:
            LOGGER.error(
                "USDZ Blender process did not terminate promptly",
                extra={"event": "usdz_process_kill_timeout"},
            )

    async def _export_remote(self, glb_bytes: bytes) -> ARExportResult:
        if self.worker_url is None:
            raise ARExportError("Blender worker URL is not configured")
        if self._http_client is None:
            raise ARExportError("USDZ worker HTTP client is not initialized")
        headers = {"Content-Type": "model/gltf-binary"}
        if self._worker_token is not None:
            headers["X-Internal-Token"] = self._worker_token
        try:
            response = await self._http_client.post(
                "{0}/export-usdz".format(self.worker_url),
                content=glb_bytes,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            error = ARExportTimeoutError(
                "USDZ worker exceeded the configured request deadline"
            )
            if self.settings.USDZ_FALLBACK_ON_FAILURE:
                return self._fallback(type(exc).__name__)
            raise error from exc
        except httpx.HTTPError as exc:
            if self.settings.USDZ_FALLBACK_ON_FAILURE:
                return self._fallback(type(exc).__name__)
            raise ARExportError(
                "USDZ worker transport failed: {0}".format(
                    type(exc).__name__
                )
            ) from exc
        if response.status_code == 504:
            if self.settings.USDZ_FALLBACK_ON_FAILURE:
                return self._fallback("remote_timeout")
            raise ARExportTimeoutError(
                "USDZ worker reported a processing timeout"
            )
        if not response.is_success:
            if self.settings.USDZ_FALLBACK_ON_FAILURE:
                return self._fallback(
                    "remote_http_{0}".format(response.status_code)
                )
            raise ARExportError(
                "USDZ worker returned HTTP {0}: {1}".format(
                    response.status_code,
                    response.text.strip()[:500] or "no diagnostic output",
                )
            )
        data = bytes(response.content)
        try:
            validate_usdz(data, self.settings.USDZ_MAX_OUTPUT_BYTES)
        except ValueError as exc:
            if self.settings.USDZ_FALLBACK_ON_FAILURE:
                return self._fallback("invalid_remote_usdz")
            raise ARExportError(
                "USDZ worker returned an invalid package"
            ) from exc
        fallback_used = (
            response.headers.get("x-ar-fallback", "").lower() == "true"
        )
        return ARExportResult(data=data, fallback_used=fallback_used)

    async def _export_local(self, glb_bytes: bytes) -> ARExportResult:
        with tempfile.TemporaryDirectory(prefix="webar-usdz-") as temp_dir:
            temp_path = Path(temp_dir)
            input_path = temp_path / "model.glb"
            output_path = temp_path / "model.usdz"
            input_path.write_bytes(glb_bytes)
            process_options = {
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
            }
            if os.name == "nt":
                process_options["creationflags"] = (
                    subprocess.CREATE_NO_WINDOW
                )
            try:
                process = await asyncio.create_subprocess_exec(
                    *self._arguments(input_path, output_path),
                    **process_options
                )
            except (FileNotFoundError, OSError) as exc:
                if self.settings.USDZ_FALLBACK_ON_FAILURE:
                    return self._fallback(type(exc).__name__)
                raise ARExportError(
                    "Blender could not be started"
                ) from exc

            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(),
                    timeout=self.settings.USDZ_PROCESS_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError as exc:
                await self._terminate(process)
                if self.settings.USDZ_FALLBACK_ON_FAILURE:
                    return self._fallback("timeout")
                raise ARExportTimeoutError(
                    "USDZ export exceeded its deadline"
                ) from exc
            except asyncio.CancelledError:
                await self._terminate(process)
                raise

            if process.returncode != 0 or not output_path.is_file():
                if self.settings.USDZ_FALLBACK_ON_FAILURE:
                    return self._fallback(
                        "blender_exit_{0}".format(process.returncode)
                    )
                diagnostic = (stderr or stdout).decode(
                    "utf-8", errors="replace"
                )[-2000:]
                raise ARExportError(
                    "Blender USDZ export failed: {0}".format(diagnostic)
                )

            try:
                data = output_path.read_bytes()
                validate_usdz(
                    data, self.settings.USDZ_MAX_OUTPUT_BYTES
                )
            except (OSError, ValueError) as exc:
                if self.settings.USDZ_FALLBACK_ON_FAILURE:
                    return self._fallback(type(exc).__name__)
                raise ARExportError(
                    "Blender produced an invalid USDZ package"
                ) from exc
            return ARExportResult(data=data, fallback_used=False)

    async def export_glb(self, glb_bytes: bytes) -> ARExportResult:
        validate_glb(
            glb_bytes, self.settings.MAX_GENERATED_GLB_BYTES
        )
        async with self._worker_semaphore:
            if self.worker_url is not None:
                return await self._export_remote(glb_bytes)
            return await self._export_local(glb_bytes)


__all__ = [
    "ARExportError",
    "ARExportResult",
    "ARExportService",
    "ARExportTimeoutError",
    "validate_usdz",
]
