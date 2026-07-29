"""Tests for the Meshy image and multi-image provider adapter."""

import asyncio
import io
import json
from pathlib import Path
from typing import Tuple

import httpx
from PIL import Image

from app.config import Settings
from app.services.adapters.meshy_adapter import MeshyAdapter
from app.services.geometry_service import build_minimal_triangle_glb


PROJECT_ROOT = Path(__file__).resolve().parent.parent
FALLBACK_USDZ = PROJECT_ROOT / "app" / "fixtures" / "fallback_sofa.usdz"


def _png_bytes(color: Tuple[int, int, int]) -> bytes:
    image = Image.new("RGB", (8, 8), color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    image.close()
    return output.getvalue()


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        MESHY_POLL_INTERVAL_SECONDS=0.001,
        MESHY_MAX_POLL_SECONDS=1.0,
        MESHY_TARGET_POLYCOUNT=40000,
    )


def test_meshy_image_to_3d_requests_pbr_glb_and_usdz() -> None:
    glb = build_minimal_triangle_glb()
    usdz = FALLBACK_USDZ.read_bytes()
    observed = []  # type: List[httpx.Request]

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        if request.url.path.endswith("/image-to-3d"):
            assert request.headers["authorization"] == "Bearer meshy-key"
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["image_url"].startswith(
                "data:image/png;base64,"
            )
            assert payload["enable_pbr"] is True
            assert payload["should_remesh"] is True
            assert payload["target_polycount"] == 40000
            assert payload["target_formats"] == ["glb", "usdz"]
            return httpx.Response(202, json={"result": "task-1"})
        if request.url.path.endswith("/image-to-3d/task-1"):
            return httpx.Response(
                200,
                json={
                    "status": "SUCCEEDED",
                    "model_urls": {
                        "glb": "https://assets.meshy.test/model.glb",
                        "usdz": "https://assets.meshy.test/model.usdz",
                    },
                },
            )
        if request.url.path.endswith("/model.glb"):
            assert "authorization" not in request.headers
            return httpx.Response(200, content=glb)
        if request.url.path.endswith("/model.usdz"):
            assert "authorization" not in request.headers
            return httpx.Response(200, content=usdz)
        return httpx.Response(404)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = MeshyAdapter(
                "meshy-key", settings=_settings(), http_client=client
            )
            return await adapter.generate_from_images(
                [_png_bytes((120, 80, 40))]
            )

    result = asyncio.run(scenario())

    assert result.task_id == "task-1"
    assert result.glb_bytes == glb
    assert result.usdz_bytes == usdz
    assert [request.method for request in observed] == [
        "POST",
        "GET",
        "GET",
        "GET",
    ]


def test_meshy_multiview_uses_native_multi_image_contract() -> None:
    glb = build_minimal_triangle_glb()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/multi-image-to-3d"):
            payload = json.loads(request.content.decode("utf-8"))
            assert len(payload["image_urls"]) == 2
            assert "image_url" not in payload
            return httpx.Response(202, json={"result": "task-multi"})
        if request.url.path.endswith(
            "/multi-image-to-3d/task-multi"
        ):
            return httpx.Response(
                200,
                json={
                    "status": "SUCCEEDED",
                    "model_urls": {
                        "glb": "https://assets.meshy.test/multi.glb"
                    },
                },
            )
        if request.url.path.endswith("/multi.glb"):
            return httpx.Response(200, content=glb)
        return httpx.Response(404)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = MeshyAdapter(
                "meshy-key", settings=_settings(), http_client=client
            )
            return await adapter.generate_from_images(
                [
                    _png_bytes((120, 80, 40)),
                    _png_bytes((40, 80, 120)),
                ]
            )

    result = asyncio.run(scenario())

    assert result.glb_bytes == glb
    assert result.usdz_bytes is None
