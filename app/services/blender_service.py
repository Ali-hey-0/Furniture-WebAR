"""Asynchronous lifecycle manager for the headless Blender zoning pipeline."""

import asyncio
import logging
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional, Tuple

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

    async def process_glb(self, input_glb_bytes: bytes) -> bytes:
        """Return a normalized zoned GLB or pass through when Blender is absent."""

        if not isinstance(input_glb_bytes, bytes):
            raise TypeError("input_glb_bytes must be bytes")
        validate_glb(
            input_glb_bytes, self.settings.MAX_GENERATED_GLB_BYTES
        )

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


__all__ = [
    "BlenderPipelineService",
    "BlenderProcessingError",
    "BlenderProcessTimeoutError",
]
