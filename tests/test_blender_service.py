"""Tests for Blender subprocess orchestration and script argument parsing."""

import asyncio
from pathlib import Path
from typing import Any, Tuple
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app, get_blender_pipeline
from app.scripts.blender_zoning import (
    DEFAULT_LEG_HEIGHT_RATIO,
    DEFAULT_TARGET_TRIANGLES,
    extract_script_arguments,
    parse_arguments,
)
from app.services.blender_service import (
    BlenderPipelineService,
    BlenderProcessingError,
    BlenderProcessTimeoutError,
)
from app.services.geometry_service import build_minimal_triangle_glb, validate_glb


def _settings(**overrides: Any) -> Settings:
    values = {
        "BLENDER_EXECUTABLE_PATH": "blender-test",
        "BLENDER_PROCESS_TIMEOUT_SECONDS": 1.0,
        "BLENDER_FALLBACK_ON_MISSING": True,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class CompletedProcess:
    def __init__(
        self,
        stdout: bytes = b"Blender completed",
        stderr: bytes = b"",
        returncode: int = 0,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.killed = False

    async def communicate(self) -> Tuple[bytes, bytes]:
        return self.stdout, self.stderr

    def kill(self) -> None:
        self.killed = True


class HangingProcess:
    def __init__(self) -> None:
        self.returncode = None
        self.killed = False
        self._release = None

    async def communicate(self) -> Tuple[bytes, bytes]:
        if self.killed:
            return b"", b"killed"
        if self._release is None:
            self._release = asyncio.Event()
        await self._release.wait()
        return b"", b"killed"

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        if self._release is not None:
            self._release.set()


def test_successful_blender_execution_returns_output_glb() -> None:
    input_glb = build_minimal_triangle_glb()
    output_glb = build_minimal_triangle_glb()
    observed_arguments = []  # type: List[str]

    async def fake_create_subprocess_exec(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del kwargs
        observed_arguments.extend(arguments)
        output_index = arguments.index("--output") + 1
        Path(arguments[output_index]).write_bytes(output_glb)
        return CompletedProcess()

    async def scenario() -> bytes:
        service = BlenderPipelineService(settings=_settings())
        with patch(
            "app.services.blender_service.asyncio.create_subprocess_exec",
            new=fake_create_subprocess_exec,
        ):
            return await service.process_glb(input_glb)

    result = asyncio.run(scenario())

    assert result == output_glb
    validate_glb(result)
    assert observed_arguments[0] == "blender-test"
    assert "--background" in observed_arguments
    assert "--factory-startup" in observed_arguments
    assert "--disable-autoexec" in observed_arguments
    assert "--python-exit-code" in observed_arguments
    assert "--leg-ratio" in observed_arguments
    assert "--target-triangles" in observed_arguments


def test_blender_timeout_kills_process_and_raises_service_error() -> None:
    process = HangingProcess()

    async def fake_create_subprocess_exec(
        *arguments: str, **kwargs: Any
    ) -> HangingProcess:
        del arguments, kwargs
        return process

    async def scenario() -> None:
        service = BlenderPipelineService(
            settings=_settings(),
            process_timeout_seconds=0.01,
        )
        with patch(
            "app.services.blender_service.asyncio.create_subprocess_exec",
            new=fake_create_subprocess_exec,
        ):
            await service.process_glb(build_minimal_triangle_glb())

    with pytest.raises(BlenderProcessTimeoutError, match="exceeded"):
        asyncio.run(scenario())
    assert process.killed


def test_missing_blender_binary_returns_input_glb_when_fallback_enabled() -> None:
    input_glb = build_minimal_triangle_glb()

    async def missing_binary(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del arguments, kwargs
        raise FileNotFoundError("blender-test")

    async def scenario() -> bytes:
        service = BlenderPipelineService(settings=_settings())
        with patch(
            "app.services.blender_service.asyncio.create_subprocess_exec",
            new=missing_binary,
        ):
            return await service.process_glb(input_glb)

    assert asyncio.run(scenario()) == input_glb


def test_missing_blender_binary_raises_when_fallback_disabled() -> None:
    async def missing_binary(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del arguments, kwargs
        raise FileNotFoundError("blender-test")

    async def scenario() -> None:
        service = BlenderPipelineService(
            settings=_settings(BLENDER_FALLBACK_ON_MISSING=False)
        )
        with patch(
            "app.services.blender_service.asyncio.create_subprocess_exec",
            new=missing_binary,
        ):
            await service.process_glb(build_minimal_triangle_glb())

    with pytest.raises(BlenderProcessingError, match="not found"):
        asyncio.run(scenario())


def test_remote_blender_worker_returns_valid_glb_with_private_token() -> None:
    input_glb = build_minimal_triangle_glb()
    observed = {}

    def handler(request: httpx.Request) -> httpx.Response:
        observed["url"] = str(request.url)
        observed["token"] = request.headers.get("x-internal-token")
        observed["content_type"] = request.headers.get("content-type")
        observed["body"] = request.content
        return httpx.Response(
            200,
            content=input_glb,
            headers={"content-type": "model/gltf-binary"},
        )

    async def scenario() -> bytes:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            service = BlenderPipelineService(
                settings=_settings(
                    BLENDER_WORKER_URL="http://blender-worker:8010",
                    BLENDER_WORKER_TOKEN="worker-secret",
                    MAX_BLENDER_WORKERS=1,
                ),
                http_client=client,
            )
            return await service.process_glb(input_glb)

    result = asyncio.run(scenario())

    assert result == input_glb
    assert observed == {
        "url": "http://blender-worker:8010/process",
        "token": "worker-secret",
        "content_type": "model/gltf-binary",
        "body": input_glb,
    }


def test_blender_worker_concurrency_is_strictly_one() -> None:
    with pytest.raises(ValueError, match="less than or equal to 1"):
        _settings(MAX_BLENDER_WORKERS=2)


def test_nonzero_blender_exit_raises_diagnostic_service_error() -> None:
    async def failed_process(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del arguments, kwargs
        return CompletedProcess(
            stdout=b"processing",
            stderr=b"UV unwrap failed",
            returncode=3,
        )

    async def scenario() -> None:
        service = BlenderPipelineService(settings=_settings())
        with patch(
            "app.services.blender_service.asyncio.create_subprocess_exec",
            new=failed_process,
        ):
            await service.process_glb(build_minimal_triangle_glb())

    with pytest.raises(BlenderProcessingError, match="UV unwrap failed"):
        asyncio.run(scenario())


def test_blender_script_extracts_arguments_after_separator() -> None:
    raw_arguments = [
        "blender",
        "--background",
        "--python",
        "blender_zoning.py",
        "--",
        "--input",
        "source.glb",
        "--output",
        "result.glb",
        "--leg-ratio",
        "0.24",
    ]

    extracted = extract_script_arguments(raw_arguments)
    parsed = parse_arguments(raw_arguments)

    assert extracted[0] == "--input"
    assert parsed.input_path == Path("source.glb")
    assert parsed.output_path == Path("result.glb")
    assert parsed.leg_ratio == pytest.approx(0.24)
    assert parsed.target_triangles == DEFAULT_TARGET_TRIANGLES


def test_blender_script_uses_default_ratio_and_rejects_out_of_range() -> None:
    parsed = parse_arguments(
        ["--input", "source.glb", "--output", "result.glb"]
    )

    assert parsed.leg_ratio == pytest.approx(DEFAULT_LEG_HEIGHT_RATIO)
    assert parsed.target_triangles == DEFAULT_TARGET_TRIANGLES
    with pytest.raises(SystemExit):
        parse_arguments(
            [
                "--input",
                "source.glb",
                "--output",
                "result.glb",
                "--leg-ratio",
                "0.35",
            ]
        )


class SuccessfulBlenderStub:
    async def process_glb(self, input_glb_bytes: bytes) -> bytes:
        validate_glb(input_glb_bytes)
        return input_glb_bytes


class TimeoutBlenderStub:
    async def process_glb(self, input_glb_bytes: bytes) -> bytes:
        del input_glb_bytes
        raise BlenderProcessTimeoutError("timeout")


def test_process_zones_endpoint_returns_binary_glb() -> None:
    app.dependency_overrides[get_blender_pipeline] = (
        lambda: SuccessfulBlenderStub()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/geometry/process-zones",
                files={
                    "mesh": (
                        "generated.glb",
                        build_minimal_triangle_glb(),
                        "model/gltf-binary",
                    )
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.headers["content-type"] == "model/gltf-binary"
    assert "zoned_mesh.glb" in response.headers["content-disposition"]
    validate_glb(response.content)


def test_process_zones_endpoint_maps_timeout_to_504() -> None:
    app.dependency_overrides[get_blender_pipeline] = (
        lambda: TimeoutBlenderStub()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/geometry/process-zones",
                files={
                    "mesh": (
                        "generated.glb",
                        build_minimal_triangle_glb(),
                        "application/octet-stream",
                    )
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 504
    assert response.json()["detail"]["code"] == "processing_timeout"
