"""Tests for USDZ export, fallback behavior, endpoint, and CORS."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app, get_ar_export_service
from app.scripts.blender_usdz import parse_arguments
from app.services.ar_export_service import (
    ARExportResult,
    ARExportService,
    validate_usdz,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
FALLBACK_GLB = PROJECT_ROOT / "app" / "fixtures" / "fallback_sofa.glb"
FALLBACK_USDZ = PROJECT_ROOT / "app" / "fixtures" / "fallback_sofa.usdz"


def _settings(**overrides: object) -> Settings:
    values = {
        "BLENDER_EXECUTABLE_PATH": "blender-test",
        "USDZ_FALLBACK_FIXTURE_PATH": str(FALLBACK_USDZ),
        "USDZ_FALLBACK_ON_FAILURE": True,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_fallback_usdz_fixture_is_valid() -> None:
    data = FALLBACK_USDZ.read_bytes()
    validate_usdz(data, 5 * 1024 * 1024)


def test_export_uses_fixture_when_blender_is_missing() -> None:
    service = ARExportService(settings=_settings())
    with patch(
        "asyncio.create_subprocess_exec",
        new=AsyncMock(side_effect=FileNotFoundError()),
    ):
        result = asyncio.run(service.export_glb(FALLBACK_GLB.read_bytes()))

    assert result.fallback_used
    assert result.data == FALLBACK_USDZ.read_bytes()


def test_blender_usdz_argument_parser() -> None:
    arguments = parse_arguments(
        [
            "blender",
            "--background",
            "--",
            "--input",
            "source.glb",
            "--output",
            "model.usdz",
        ]
    )

    assert arguments.input == Path("source.glb")
    assert arguments.output == Path("model.usdz")


def test_remote_usdz_worker_returns_product_specific_package() -> None:
    observed = {}

    def handler(request: httpx.Request) -> httpx.Response:
        observed["url"] = str(request.url)
        observed["token"] = request.headers.get("x-internal-token")
        observed["body"] = request.content
        return httpx.Response(
            200,
            content=FALLBACK_USDZ.read_bytes(),
            headers={
                "content-type": "model/vnd.usdz+zip",
                "x-ar-fallback": "false",
            },
        )

    async def scenario() -> ARExportResult:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            service = ARExportService(
                settings=_settings(
                    BLENDER_WORKER_URL="http://blender-worker:8010",
                    BLENDER_WORKER_TOKEN="worker-secret",
                    USDZ_FALLBACK_ON_FAILURE=False,
                ),
                http_client=client,
            )
            return await service.export_glb(FALLBACK_GLB.read_bytes())

    result = asyncio.run(scenario())

    assert result.fallback_used is False
    assert result.data == FALLBACK_USDZ.read_bytes()
    assert observed == {
        "url": "http://blender-worker:8010/export-usdz",
        "token": "worker-secret",
        "body": FALLBACK_GLB.read_bytes(),
    }


class ARExporterStub:
    async def export_glb(self, glb_bytes: bytes) -> ARExportResult:
        assert glb_bytes == FALLBACK_GLB.read_bytes()
        return ARExportResult(
            data=FALLBACK_USDZ.read_bytes(),
            fallback_used=True,
        )


def test_ar_export_endpoint_returns_quicklook_media_type() -> None:
    app.dependency_overrides[get_ar_export_service] = (
        lambda: ARExporterStub()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/ar/export-usdz",
                files={
                    "mesh": (
                        "model.glb",
                        FALLBACK_GLB.read_bytes(),
                        "model/gltf-binary",
                    )
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "model/vnd.usdz+zip"
    )
    assert response.headers["x-ar-fallback"] == "fixture"
    validate_usdz(response.content, 5 * 1024 * 1024)


def test_cors_preflight_allows_local_frontend() -> None:
    with TestClient(app) as client:
        response = client.options(
            "/api/v1/pipeline/process",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == (
        "http://localhost:3000"
    )
    assert "POST" in response.headers["access-control-allow-methods"]


def test_cors_does_not_reflect_untrusted_origin() -> None:
    with TestClient(app) as client:
        response = client.options(
            "/api/v1/pipeline/process",
            headers={
                "Origin": "https://attacker.invalid",
                "Access-Control-Request-Method": "POST",
            },
        )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers
