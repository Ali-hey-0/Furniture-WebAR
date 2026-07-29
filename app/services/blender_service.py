"""Asynchronous lifecycle manager for the headless Blender zoning pipeline."""

import asyncio
import logging
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional, Tuple

import httpx

from app.config import Settings
from app.services.geometry_service import validate_glb


LOGGER = logging.getLogger(__name__)


class BlenderProcessingError(RuntimeError):
    """Raised when Blender starts but cannot produce a valid zoned GLB."""


class BlenderProcessTimeoutError(BlenderProcessingError):
    """Raised when Blender exceeds the configured execution deadline."""


class BlenderPipelineService:
    """Run the zoning script through a bounded, headless Blender subprocess."""

    def __init__(
        self,
        blender_executable_path: Optional[str] = None,
        settings: Optional[Settings] = None,
        process_timeout_seconds: Optional[float] = None,
        script_path: Optional[Path] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.settings = settings or Settings()
        configured_executable = (
            blender_executable_path
            if blender_executable_path is not None
            else self.settings.BLENDER_EXECUTABLE_PATH
        )
        if not isinstance(configured_executable, str) or not configured_executable.strip():
            raise ValueError("blender_executable_path must be a non-empty string")
        self.blender_executable_path = configured_executable.strip()

        timeout = (
            float(process_timeout_seconds)
            if process_timeout_seconds is not None
            else self.settings.BLENDER_PROCESS_TIMEOUT_SECONDS
        )
        if timeout <= 0.0:
            raise ValueError("process_timeout_seconds must be positive")
        self.process_timeout_seconds = timeout

        self.script_path = (
            Path(script_path).resolve()
            if script_path is not None
            else Path(__file__).resolve().parent.parent
            / "scripts"
            / "blender_zoning.py"
        )
        if not self.script_path.is_file():
            raise ValueError(
                "Blender zoning script does not exist: {0}".format(
                    self.script_path
                )
            )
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
                    read=self.process_timeout_seconds + 15.0,
                    write=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
                    pool=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
                ),
                follow_redirects=False,
                limits=httpx.Limits(
                    max_connections=self.settings.MAX_BLENDER_WORKERS,
                    max_keepalive_connections=self.settings.MAX_BLENDER_WORKERS,
                ),
                headers={"User-Agent": "ARCore-Blender-Client/1.0"},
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

    @staticmethod
    def _decode_process_output(output: bytes, maximum_characters: int = 4000) -> str:
        decoded = output.decode("utf-8", errors="replace").strip()
        if len(decoded) > maximum_characters:
            return decoded[-maximum_characters:]
        return decoded

    def _subprocess_arguments(
        self, input_path: Path, output_path: Path
    ) -> Tuple[str, ...]:
        return (
            self.blender_executable_path,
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
            "--leg-ratio",
            "{0:.6f}".format(self.settings.BLENDER_LEG_HEIGHT_RATIO),
            "--target-triangles",
            str(self.settings.BLENDER_TARGET_TRIANGLES),
        )

    @staticmethod
    async def _terminate_process(process: Any) -> None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(process.communicate(), timeout=5.0)
        except asyncio.TimeoutError:
            LOGGER.error(
                "Blender process did not terminate promptly after kill",
                extra={"event": "blender_process_kill_timeout"},
            )

    async def _process_remote(self, input_glb_bytes: bytes) -> bytes:
        if self.worker_url is None:
            raise BlenderProcessingError("Blender worker URL is not configured")
        if self._http_client is None:
            raise BlenderProcessingError(
                "Blender worker HTTP client is not initialized"
            )
        headers = {"Content-Type": "model/gltf-binary"}
        if self._worker_token is not None:
            headers["X-Internal-Token"] = self._worker_token
        try:
            response = await self._http_client.post(
                "{0}/process".format(self.worker_url),
                content=input_glb_bytes,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            raise BlenderProcessTimeoutError(
                "Blender worker exceeded the configured request deadline"
            ) from exc
        except httpx.HTTPError as exc:
            raise BlenderProcessingError(
                "Blender worker transport failed: {0}".format(
                    type(exc).__name__
                )
            ) from exc

        if response.status_code == 504:
            raise BlenderProcessTimeoutError(
                "Blender worker reported a processing timeout"
            )
        if not response.is_success:
            diagnostic = response.text.strip()[:500]
            raise BlenderProcessingError(
                "Blender worker returned HTTP {0}: {1}".format(
                    response.status_code,
                    diagnostic or "no diagnostic output",
                )
            )
        output_glb_bytes = bytes(response.content)
        try:
            validate_glb(
                output_glb_bytes,
                self.settings.MAX_GENERATED_GLB_BYTES,
            )
        except ValueError as exc:
            raise BlenderProcessingError(
                "Blender worker returned an invalid GLB: {0}".format(exc)
            ) from exc
        return output_glb_bytes

    async def _process_local(self, input_glb_bytes: bytes) -> bytes:
        """Run one local Blender process and return a validated GLB."""

        with tempfile.TemporaryDirectory(prefix="webar-blender-") as temporary_dir:
            temporary_path = Path(temporary_dir)
            input_path = temporary_path / "input.glb"
            output_path = temporary_path / "zoned.glb"
            input_path.write_bytes(input_glb_bytes)
            arguments = self._subprocess_arguments(input_path, output_path)

            process_kwargs = {
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
            }
            if os.name == "nt":
                process_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            try:
                process = await asyncio.create_subprocess_exec(
                    *arguments, **process_kwargs
                )
            except FileNotFoundError as exc:
                if self.settings.BLENDER_FALLBACK_ON_MISSING:
                    LOGGER.warning(
                        "Blender executable is unavailable; returning unprocessed GLB",
                        extra={
                            "event": "blender_missing_passthrough",
                            "blender_executable_path": self.blender_executable_path,
                            "glb_bytes": len(input_glb_bytes),
                        },
                    )
                    return input_glb_bytes
                raise BlenderProcessingError(
                    "Blender executable was not found"
                ) from exc
            except OSError as exc:
                raise BlenderProcessingError(
                    "failed to launch Blender: {0}".format(type(exc).__name__)
                ) from exc

            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    process.communicate(),
                    timeout=self.process_timeout_seconds,
                )
            except asyncio.TimeoutError as exc:
                await self._terminate_process(process)
                raise BlenderProcessTimeoutError(
                    "Blender processing exceeded {0:.3f} seconds".format(
                        self.process_timeout_seconds
                    )
                ) from exc
            except asyncio.CancelledError:
                await self._terminate_process(process)
                raise

            stdout_text = self._decode_process_output(stdout_bytes)
            stderr_text = self._decode_process_output(stderr_bytes)
            if process.returncode != 0:
                LOGGER.error(
                    "Blender zoning subprocess failed",
                    extra={
                        "event": "blender_process_failed",
                        "return_code": process.returncode,
                        "stdout_tail": stdout_text,
                        "stderr_tail": stderr_text,
                    },
                )
                raise BlenderProcessingError(
                    "Blender exited with status {0}: {1}".format(
                        process.returncode,
                        stderr_text or stdout_text or "no diagnostic output",
                    )
                )
            if not output_path.is_file():
                raise BlenderProcessingError(
                    "Blender completed without creating an output GLB"
                )

            try:
                output_glb_bytes = output_path.read_bytes()
                validate_glb(
                    output_glb_bytes,
                    self.settings.MAX_GENERATED_GLB_BYTES,
                )
            except (OSError, ValueError) as exc:
                raise BlenderProcessingError(
                    "Blender produced an invalid output GLB: {0}".format(exc)
                ) from exc

            LOGGER.info(
                "Blender zoning subprocess completed",
                extra={
                    "event": "blender_process_completed",
                    "input_glb_bytes": len(input_glb_bytes),
                    "output_glb_bytes": len(output_glb_bytes),
                    "stdout_tail": stdout_text,
                },
            )
            return output_glb_bytes

    async def process_glb(self, input_glb_bytes: bytes) -> bytes:
        """Return a normalized GLB through a strictly bounded worker slot."""

        if not isinstance(input_glb_bytes, bytes):
            raise TypeError("input_glb_bytes must be bytes")
        validate_glb(
            input_glb_bytes, self.settings.MAX_GENERATED_GLB_BYTES
        )
        async with self._worker_semaphore:
            if self.worker_url is not None:
                return await self._process_remote(input_glb_bytes)
            return await self._process_local(input_glb_bytes)


__all__ = [
    "BlenderPipelineService",
    "BlenderProcessingError",
    "BlenderProcessTimeoutError",
]
