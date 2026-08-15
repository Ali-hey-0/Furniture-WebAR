"""Tests for async geometry providers and the FastAPI upload endpoint."""

import asyncio
import io
import json
import mimetypes
import struct
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import app, get_geometry_generator
from app.services.adapters.meshy_adapter import MeshyGenerationResult
from app.services.geometry_service import (
    FALLBACK_GLB_PATH,
    GeometryGenerationError,
    GeometryGenerator,
    apply_uniform_scale_to_glb,
    build_minimal_triangle_glb,
    extract_glb_dimensions,
    validate_glb,
)


def _png_bytes() -> bytes:
    image = np.zeros((16, 16, 3), dtype=np.uint8)
    image[:, :, 0] = 130
    image[:, :, 1] = 90
    image[:, :, 2] = 55
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="PNG")
    return buffer.getvalue()


def _settings(**overrides: Any) -> Settings:
    values = {
        "TRIPO3D_API_KEY": None,
        "HUGGINGFACE_API_TOKEN": None,
        "FALLBACK_TO_MOCK": True,
        "TRIPO3D_POLL_INTERVAL_SECONDS": 0.001,
        "TRIPO3D_MAX_POLL_SECONDS": 1.0,
        "TRIPO3D_RETRY_BASE_SECONDS": 0.001,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_fallback_fixture_is_scaled_and_zoned_furniture() -> None:
    fallback = FALLBACK_GLB_PATH.read_bytes()

    validate_glb(fallback)
    assert fallback != build_minimal_triangle_glb()
    assert fallback[:4] == b"glTF"
    assert struct.unpack("<I", fallback[4:8])[0] == 2
    json_chunk_length, json_chunk_type = struct.unpack("<II", fallback[12:20])
    assert json_chunk_type == 0x4E4F534A
    document = json.loads(
        fallback[20 : 20 + json_chunk_length].decode("utf-8").rstrip(" ")
    )
    assert [node["name"] for node in document["nodes"]] == [
        "zone_body",
        "zone_legs",
    ]
    assert document["asset"]["extras"]["units"] == "meters"
    assert document["asset"]["extras"]["dimensions"] == {
        "width": 2.2,
        "height": 1.28,
        "depth": 0.94,
    }
    assert all(
        mesh["primitives"][0]["mode"] == 4
        for mesh in document["meshes"]
    )


def test_tripo_proxy_url_is_forwarded_to_httpx_client() -> None:
    observed = {}  # type: Dict[str, Any]

    class AsyncClientStub:
        def __init__(self, **kwargs: Any) -> None:
            observed.update(kwargs)

        async def aclose(self) -> None:
            return None

    with patch(
        "app.services.geometry_service.httpx.AsyncClient",
        new=AsyncClientStub,
    ):
        GeometryGenerator(
            settings=_settings(
                TRIPO_PROXY_URL="https://proxy.example:8443"
            )
        )

    assert observed["proxy"] == "https://proxy.example:8443"


def test_fallback_geometry_reports_exact_metric_extents() -> None:
    dimensions = extract_glb_dimensions(FALLBACK_GLB_PATH.read_bytes())

    assert dimensions.width_m == pytest.approx(2.2)
    assert dimensions.height_m == pytest.approx(1.28)
    assert dimensions.depth_m == pytest.approx(0.94)


def test_uniform_glb_scale_updates_all_metric_extents() -> None:
    scaled = apply_uniform_scale_to_glb(
        FALLBACK_GLB_PATH.read_bytes(), 0.5
    )

    dimensions = extract_glb_dimensions(scaled)

    assert dimensions.width_m == pytest.approx(1.1)
    assert dimensions.height_m == pytest.approx(0.64)
    assert dimensions.depth_m == pytest.approx(0.47)


def test_multiview_fallback_retains_source_count_and_provenance() -> None:
    async def scenario() -> Any:
        generator = GeometryGenerator(settings=_settings())
        try:
            return await generator.generate_mesh_from_images_result(
                [_png_bytes(), _png_bytes()]
            )
        finally:
            await generator.aclose()

    result = asyncio.run(scenario())

    assert result.fallback_used is True
    assert result.provider == "mock"
    assert result.source_count == 2
    validate_glb(result.glb_bytes)


def test_tripo_api_key_integration_flow_uses_upload_task_poll_and_download() -> None:
    generated_glb = build_minimal_triangle_glb()
    observed_requests = []  # type: List[httpx.Request]

    def handler(request: httpx.Request) -> httpx.Response:
        observed_requests.append(request)
        if request.url.host == "api.tripo3d.ai":
            assert request.headers["authorization"] == "Bearer tripo-test-key"
        else:
            assert "authorization" not in request.headers
        if request.url.path.endswith("/upload/sts"):
            assert b'name="file"' in request.content
            return httpx.Response(
                200,
                json={"code": 0, "data": {"image_token": "image-token-1"}},
            )
        if request.method == "POST" and request.url.path.endswith("/task"):
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["type"] == "image_to_model"
            assert payload["model_version"] == "P1-20260311"
            assert payload["file"]["file_token"] == "image-token-1"
            assert payload["face_limit"] == 20000
            assert payload["texture"] is True
            assert payload["pbr"] is True
            assert payload["texture_quality"] == "extreme"
            assert payload["enable_image_autofix"] is True
            assert payload["texture_alignment"] == "original_image"
            assert payload["orientation"] == "align_image"
            assert payload["auto_size"] is True
            assert "export_uv" not in payload
            return httpx.Response(
                200,
                json={"code": 0, "data": {"task_id": "task-1"}},
            )
        if request.url.path.endswith("/task/task-1"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "status": "success",
                        "output": {"model": "https://cdn.example/model.glb"},
                    },
                },
            )
        if request.url == httpx.URL("https://cdn.example/model.glb"):
            return httpx.Response(
                200,
                content=generated_glb,
                headers={"content-type": "model/gltf-binary"},
            )
        return httpx.Response(404)

    async def scenario() -> bytes:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            generator = GeometryGenerator(
                settings=_settings(TRIPO3D_API_KEY="tripo-test-key"),
                http_client=client,
            )
            return await generator.generate_mesh_from_image(_png_bytes())

    result = asyncio.run(scenario())

    assert result == generated_glb
    assert [request.method for request in observed_requests] == [
        "POST",
        "POST",
        "GET",
        "GET",
    ]


def test_tripo_multiview_uses_native_four_slot_contract() -> None:
    generated_glb = build_minimal_triangle_glb()
    upload_count = 0
    observed_task = {}  # type: Dict[str, Any]

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal upload_count
        if request.url.path.endswith("/upload/sts"):
            upload_count += 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"image_token": "image-token-{0}".format(upload_count)},
                },
            )
        if request.method == "POST" and request.url.path.endswith("/task"):
            observed_task.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={"code": 0, "data": {"task_id": "multiview-task"}},
            )
        if request.url.path.endswith("/task/multiview-task"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "status": "success",
                        "output": {
                            "pbr_model": "https://cdn.example/multiview.glb"
                        },
                    },
                },
            )
        if request.url == httpx.URL("https://cdn.example/multiview.glb"):
            return httpx.Response(200, content=generated_glb)
        return httpx.Response(404)

    async def scenario() -> bytes:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            generator = GeometryGenerator(
                settings=_settings(TRIPO3D_API_KEY="tripo-test-key"),
                http_client=client,
            )
            return await generator.generate_mesh_from_images(
                [_png_bytes(), _png_bytes(), _png_bytes(), _png_bytes()]
            )

    result = asyncio.run(scenario())

    assert result == generated_glb
    assert upload_count == 4
    assert observed_task["type"] == "multiview_to_model"
    assert len(observed_task["files"]) == 4
    assert [
        item.get("file_token") for item in observed_task["files"]
    ] == [
        "image-token-1",
        "image-token-2",
        "image-token-3",
        "image-token-4",
    ]
    assert observed_task["model_version"] == "P1-20260311"
    assert observed_task["texture_quality"] == "extreme"
    assert observed_task["texture_alignment"] == "original_image"
    assert observed_task["orientation"] == "align_image"
    assert observed_task["auto_size"] is True


def test_tripo_v3_request_keeps_supported_texture_quality() -> None:
    generated_glb = build_minimal_triangle_glb()
    observed_task = {}  # type: Dict[str, Any]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/upload/sts"):
            return httpx.Response(
                200,
                json={"code": 0, "data": {"image_token": "image-token"}},
            )
        if request.method == "POST" and request.url.path.endswith("/task"):
            observed_task.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={"code": 0, "data": {"task_id": "v3-task"}},
            )
        if request.url.path.endswith("/task/v3-task"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "status": "success",
                        "output": {"model": "https://cdn.example/v3.glb"},
                    },
                },
            )
        if request.url == httpx.URL("https://cdn.example/v3.glb"):
            return httpx.Response(200, content=generated_glb)
        return httpx.Response(404)

    async def scenario() -> bytes:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            generator = GeometryGenerator(
                settings=_settings(
                    TRIPO3D_API_KEY="tripo-test-key",
                    TRIPO3D_MODEL_VERSION="v3.1-20260211",
                    TRIPO3D_TEXTURE_QUALITY="detailed",
                ),
                http_client=client,
            )
            return await generator.generate_mesh_from_image(_png_bytes())

    result = asyncio.run(scenario())

    assert result == generated_glb
    assert observed_task["texture_quality"] == "detailed"
    assert observed_task["geometry_quality"] == "standard"


def test_tripo_geometry_only_disables_texture_and_pbr() -> None:
    generated_glb = build_minimal_triangle_glb()
    observed_task = {}  # type: Dict[str, Any]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/upload/sts"):
            return httpx.Response(
                200,
                json={"code": 0, "data": {"image_token": "image-token"}},
            )
        if request.method == "POST" and request.url.path.endswith("/task"):
            observed_task.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={"code": 0, "data": {"task_id": "geometry-task"}},
            )
        if request.url.path.endswith("/task/geometry-task"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "status": "success",
                        "output": {"model": "https://cdn.example/geometry.glb"},
                    },
                },
            )
        if request.url == httpx.URL("https://cdn.example/geometry.glb"):
            return httpx.Response(200, content=generated_glb)
        return httpx.Response(404)

    async def scenario() -> bytes:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            generator = GeometryGenerator(
                settings=_settings(
                    TRIPO3D_API_KEY="tripo-test-key",
                    TRIPO3D_TEXTURE_ENABLED=False,
                    TRIPO3D_PBR_ENABLED=False,
                ),
                http_client=client,
            )
            return await generator.generate_mesh_from_image(_png_bytes())

    result = asyncio.run(scenario())

    assert result == generated_glb
    assert observed_task["texture"] is False
    assert observed_task["pbr"] is False
    assert "texture_quality" not in observed_task
    assert "texture_alignment" not in observed_task
    assert "orientation" not in observed_task


def test_glb_static_assets_use_model_mime_type() -> None:
    assert mimetypes.guess_type("furniture.glb")[0] == "model/gltf-binary"


def test_huggingface_gradio_client_returns_downloaded_glb() -> None:
    generated_glb = build_minimal_triangle_glb()
    observed = {}  # type: Dict[str, Any]

    class SuccessfulGradioClient:
        def __init__(
            self, space_id: str, **kwargs: Any
        ) -> None:
            observed["space_id"] = space_id
            observed["client_kwargs"] = kwargs

        def predict(
            self, uploaded_file: Dict[str, str], api_name: str
        ) -> Dict[str, Dict[str, str]]:
            input_path = Path(uploaded_file["path"])
            assert input_path.read_bytes() == _png_bytes()
            assert input_path.suffix == ".png"
            output_directory = Path(
                observed["client_kwargs"]["download_files"]
            )
            output_directory.mkdir(parents=True, exist_ok=True)
            output_path = output_directory / "generated.glb"
            output_path.write_bytes(generated_glb)
            observed["api_name"] = api_name
            return {"model": {"path": str(output_path)}}

    async def scenario() -> bytes:
        generator = GeometryGenerator(
            settings=_settings(
                HUGGINGFACE_API_TOKEN="hf-test-token",
                HUGGINGFACE_SPACE_ID="stabilityai/stable-fast-3d",
                HUGGINGFACE_GRADIO_API_NAME="/generate",
            ),
            gradio_client_factory=SuccessfulGradioClient,
            gradio_file_handler=lambda path: {"path": path},
        )
        try:
            return await generator.generate_mesh_from_image(
                _png_bytes()
            )
        finally:
            await generator.aclose()

    assert asyncio.run(scenario()) == generated_glb
    assert observed["space_id"] == "stabilityai/stable-fast-3d"
    assert observed["client_kwargs"]["hf_token"] == "hf-test-token"
    assert observed["client_kwargs"]["verbose"] is False
    assert observed["api_name"] == "/generate"


def test_huggingface_discovers_current_run_button_contract() -> None:
    generated_glb = build_minimal_triangle_glb()
    observed = {}  # type: Dict[str, Any]

    class DiscoveringClient:
        def __init__(self, space_id: str, **kwargs: Any) -> None:
            del space_id
            self.download_directory = Path(kwargs["download_files"])

        def view_api(
            self, print_info: bool, return_format: str
        ) -> Dict[str, Any]:
            assert print_info is False
            assert return_format == "dict"
            return {
                "named_endpoints": {
                    "/run_button": {},
                    "/requires_bg_remove": {},
                }
            }

        def predict(self, *args: Any, **kwargs: Any) -> str:
            observed["args"] = args
            observed["api_name"] = kwargs["api_name"]
            self.download_directory.mkdir(parents=True, exist_ok=True)
            output_path = self.download_directory / "discovered.glb"
            output_path.write_bytes(generated_glb)
            return str(output_path)

    async def scenario() -> bytes:
        generator = GeometryGenerator(
            settings=_settings(
                HUGGINGFACE_API_TOKEN="hf-test-token",
                HUGGINGFACE_GRADIO_API_NAME="/predict",
            ),
            gradio_client_factory=DiscoveringClient,
            gradio_file_handler=lambda path: {"path": path},
        )
        try:
            return await generator.generate_mesh_from_image(_png_bytes())
        finally:
            await generator.aclose()

    assert asyncio.run(scenario()) == generated_glb
    assert observed["api_name"] == "/run_button"
    assert observed["args"][1:] == (0.85, "None", -1, 1024)


def test_huggingface_uses_introspected_parameter_order() -> None:
    generated_glb = build_minimal_triangle_glb()
    observed = {}  # type: Dict[str, Any]

    class ContractAwareClient:
        def __init__(self, space_id: str, **kwargs: Any) -> None:
            del space_id
            self.download_directory = Path(kwargs["download_files"])

        def view_api(
            self, print_info: bool, return_format: str
        ) -> Dict[str, Any]:
            del print_info, return_format
            return {
                "named_endpoints": {
                    "/run_button": {
                        "parameters": [
                            {"parameter_name": "image"},
                            {"parameter_name": "texture_resolution"},
                            {"parameter_name": "remesh_option"},
                            {"parameter_name": "vertex_count"},
                            {"parameter_name": "foreground_ratio"},
                        ]
                    }
                }
            }

        def predict(self, *args: Any, **kwargs: Any) -> str:
            observed["args"] = args
            observed["api_name"] = kwargs["api_name"]
            self.download_directory.mkdir(parents=True, exist_ok=True)
            output_path = self.download_directory / "contract.glb"
            output_path.write_bytes(generated_glb)
            return str(output_path)

    async def scenario() -> bytes:
        generator = GeometryGenerator(
            settings=_settings(HUGGINGFACE_API_TOKEN="hf-test-token"),
            gradio_client_factory=ContractAwareClient,
            gradio_file_handler=lambda path: {"path": path},
        )
        try:
            return await generator.generate_mesh_from_image(_png_bytes())
        finally:
            await generator.aclose()

    assert asyncio.run(scenario()) == generated_glb
    assert observed["api_name"] == "/run_button"
    assert isinstance(observed["args"][0], dict)
    assert observed["args"][1:] == (1024, "None", -1, 0.85)


def test_huggingface_gradio_connection_failure_returns_fallback() -> None:
    connection_attempts = 0

    def failing_client_factory(
        space_id: str, **kwargs: Any
    ) -> Any:
        nonlocal connection_attempts
        del space_id, kwargs
        connection_attempts += 1
        raise ConnectionError("Space unavailable")

    async def scenario() -> bytes:
        generator = GeometryGenerator(
            settings=_settings(
                HUGGINGFACE_API_TOKEN="hf-test-token",
                FALLBACK_TO_MOCK=True,
            ),
            gradio_client_factory=failing_client_factory,
            gradio_file_handler=lambda path: path,
        )
        try:
            return await generator.generate_mesh_from_image(
                _png_bytes()
            )
        finally:
            await generator.aclose()

    result = asyncio.run(scenario())

    assert connection_attempts == 1
    assert result == FALLBACK_GLB_PATH.read_bytes()
    validate_glb(result)


def test_hf_token_alias_authenticates_gradio_client() -> None:
    generated_glb = build_minimal_triangle_glb()
    observed_token = []  # type: List[str]

    class AliasTokenClient:
        def __init__(
            self, space_id: str, **kwargs: Any
        ) -> None:
            del space_id
            observed_token.append(kwargs["hf_token"])
            self.download_directory = Path(kwargs["download_files"])

        def predict(self, *args: Any, **kwargs: Any) -> str:
            del args, kwargs
            self.download_directory.mkdir(parents=True, exist_ok=True)
            output_path = self.download_directory / "alias.glb"
            output_path.write_bytes(generated_glb)
            return str(output_path)

    async def scenario() -> bytes:
        generator = GeometryGenerator(
            settings=_settings(
                HUGGINGFACE_API_TOKEN=None,
                HF_TOKEN="hf-alias-token",
            ),
            gradio_client_factory=AliasTokenClient,
            gradio_file_handler=lambda path: path,
        )
        try:
            return await generator.generate_mesh_from_image(
                _png_bytes()
            )
        finally:
            await generator.aclose()

    assert asyncio.run(scenario()) == generated_glb
    assert observed_token == ["hf-alias-token"]


def test_huggingface_api_key_alias_authenticates_gradio_client() -> None:
    generated_glb = build_minimal_triangle_glb()
    observed_token = []  # type: List[str]

    class ApiKeyAliasClient:
        def __init__(self, space_id: str, **kwargs: Any) -> None:
            del space_id
            observed_token.append(kwargs["hf_token"])
            self.download_directory = Path(kwargs["download_files"])

        def predict(self, *args: Any, **kwargs: Any) -> str:
            del args, kwargs
            self.download_directory.mkdir(parents=True, exist_ok=True)
            output_path = self.download_directory / "api-key.glb"
            output_path.write_bytes(generated_glb)
            return str(output_path)

    async def scenario() -> bytes:
        generator = GeometryGenerator(
            settings=_settings(
                HUGGINGFACE_API_TOKEN=None,
                HUGGINGFACE_API_KEY="hf-api-key-alias",
                HF_TOKEN=None,
            ),
            gradio_client_factory=ApiKeyAliasClient,
            gradio_file_handler=lambda path: path,
        )
        try:
            return await generator.generate_mesh_from_image(_png_bytes())
        finally:
            await generator.aclose()

    assert asyncio.run(scenario()) == generated_glb
    assert observed_token == ["hf-api-key-alias"]


def test_unexpected_huggingface_failure_is_contained_by_fallback() -> None:
    async def scenario() -> bytes:
        generator = GeometryGenerator(settings=_settings(
            HUGGINGFACE_API_TOKEN="hf-test-token",
            FALLBACK_TO_MOCK=True,
        ))

        async def unexpected_failure(
            image_bytes: bytes, api_token: str
        ) -> bytes:
            del image_bytes, api_token
            raise RuntimeError("unexpected provider adapter failure")

        generator._generate_with_huggingface = unexpected_failure
        try:
            return await generator.generate_mesh_from_image(_png_bytes())
        finally:
            await generator.aclose()

    result = asyncio.run(scenario())

    assert result == FALLBACK_GLB_PATH.read_bytes()
    validate_glb(result)


def test_failed_tripo_request_returns_local_fallback_when_enabled() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            json={"message": "provider offline"},
        )

    async def scenario() -> bytes:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            generator = GeometryGenerator(
                settings=_settings(TRIPO3D_API_KEY="tripo-test-key"),
                http_client=client,
            )
            return await generator.generate_mesh_from_image(_png_bytes())

    result = asyncio.run(scenario())

    assert result == FALLBACK_GLB_PATH.read_bytes()
    validate_glb(result)


def test_tripo_upload_retries_transient_failures_before_success() -> None:
    generated_glb = build_minimal_triangle_glb()
    upload_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal upload_attempts
        if request.url.path.endswith("/upload/sts"):
            upload_attempts += 1
            if upload_attempts < 3:
                return httpx.Response(
                    503,
                    json={"message": "temporary edge failure"},
                )
            return httpx.Response(
                200,
                json={"code": 0, "data": {"image_token": "retry-token"}},
            )
        if request.method == "POST" and request.url.path.endswith("/task"):
            return httpx.Response(
                200,
                json={"code": 0, "data": {"task_id": "retry-task"}},
            )
        if request.url.path.endswith("/task/retry-task"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "status": "success",
                        "output": {
                            "model": "https://cdn.example/retry.glb"
                        },
                    },
                },
            )
        if request.url == httpx.URL("https://cdn.example/retry.glb"):
            return httpx.Response(200, content=generated_glb)
        return httpx.Response(404)

    async def scenario() -> bytes:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            generator = GeometryGenerator(
                settings=_settings(
                    TRIPO3D_API_KEY="tripo-test-key",
                    TRIPO3D_MAX_ATTEMPTS=3,
                ),
                http_client=client,
            )
            return await generator.generate_mesh_from_image(_png_bytes())

    result = asyncio.run(scenario())

    assert result == generated_glb
    assert upload_attempts == 3


def test_tripo_task_creation_does_not_retry_ambiguous_server_error() -> None:
    task_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal task_attempts
        if request.url.path.endswith("/upload/sts"):
            return httpx.Response(
                200,
                json={"code": 0, "data": {"image_token": "image-token"}},
            )
        if request.method == "POST" and request.url.path.endswith("/task"):
            task_attempts += 1
            return httpx.Response(
                503,
                json={"message": "ambiguous upstream failure"},
            )
        return httpx.Response(404)

    async def scenario() -> bytes:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            generator = GeometryGenerator(
                settings=_settings(
                    TRIPO3D_API_KEY="tripo-test-key",
                    TRIPO3D_MAX_ATTEMPTS=3,
                ),
                http_client=client,
            )
            return await generator.generate_mesh_from_image(_png_bytes())

    result = asyncio.run(scenario())

    assert result == FALLBACK_GLB_PATH.read_bytes()
    assert task_attempts == 1


def test_geometry_failover_uses_meshy_after_tripo_failure() -> None:
    generated_glb = build_minimal_triangle_glb()

    class MeshyStub:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_from_images(self, source_images: Any) -> Any:
            self.calls += 1
            assert len(source_images) == 1
            return MeshyGenerationResult(
                glb_bytes=generated_glb,
                usdz_bytes=None,
                task_id="meshy-task",
            )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.tripo3d.ai"
        return httpx.Response(
            503, json={"message": "temporary provider failure"}
        )

    async def scenario() -> Any:
        meshy = MeshyStub()
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            generator = GeometryGenerator(
                settings=_settings(
                    TRIPO3D_API_KEY="tripo-test-key",
                    MESHY_API_KEY="meshy-test-key",
                ),
                http_client=client,
                meshy_adapter=meshy,
            )
            result = await generator.generate_mesh_from_image_result(
                _png_bytes()
            )
        return result, meshy.calls

    result, calls = asyncio.run(scenario())

    assert calls == 1
    assert result.provider == "meshy"
    assert result.fallback_used is False
    assert result.glb_bytes == generated_glb
    assert result.provider_errors
    assert result.provider_errors[0].startswith("tripo3d:")


def test_unauthenticated_generation_returns_fallback_without_http_request() -> None:
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(500)

    async def scenario() -> bytes:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            generator = GeometryGenerator(
                settings=_settings(),
                http_client=client,
            )
            return await generator.generate_mesh_from_image(_png_bytes())

    result = asyncio.run(scenario())

    validate_glb(result)
    assert request_count == 0


def test_generation_raises_when_no_provider_and_fallback_disabled() -> None:
    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(500))
        ) as client:
            generator = GeometryGenerator(
                settings=_settings(FALLBACK_TO_MOCK=False),
                http_client=client,
            )
            await generator.generate_mesh_from_image(_png_bytes())

    with pytest.raises(GeometryGenerationError, match="fallback is disabled"):
        asyncio.run(scenario())


class SuccessfulStubGenerator:
    async def generate_mesh_from_image(self, image_bytes: bytes) -> bytes:
        assert image_bytes.startswith(b"\x89PNG")
        return build_minimal_triangle_glb()


class FailingStubGenerator:
    async def generate_mesh_from_image(self, image_bytes: bytes) -> bytes:
        del image_bytes
        raise GeometryGenerationError(
            "provider unavailable", ["tripo3d: timeout"]
        )


def test_health_endpoint() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    "origin",
    ("http://localhost:3000", "http://127.0.0.1:3000"),
)
def test_pipeline_cors_allows_local_frontend_origins(origin: str) -> None:
    with TestClient(app) as client:
        response = client.options(
            "/api/v1/pipeline/process?sync=true",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


def test_geometry_endpoint_returns_glb_binary() -> None:
    app.dependency_overrides[get_geometry_generator] = (
        lambda: SuccessfulStubGenerator()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/geometry/generate",
                files={
                    "image": (
                        "material.png",
                        _png_bytes(),
                        "image/png",
                    )
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.headers["content-type"] == "model/gltf-binary"
    assert "generated_mesh.glb" in response.headers["content-disposition"]
    validate_glb(response.content)


def test_geometry_endpoint_rejects_unsupported_media_type() -> None:
    app.dependency_overrides[get_geometry_generator] = (
        lambda: SuccessfulStubGenerator()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/geometry/generate",
                files={"image": ("sample.txt", b"not an image", "text/plain")},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "unsupported_media_type"


def test_geometry_endpoint_rejects_empty_upload() -> None:
    app.dependency_overrides[get_geometry_generator] = (
        lambda: SuccessfulStubGenerator()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/geometry/generate",
                files={"image": ("empty.png", b"", "image/png")},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "empty_image"


def test_geometry_endpoint_returns_structured_502_on_provider_failure() -> None:
    app.dependency_overrides[get_geometry_generator] = (
        lambda: FailingStubGenerator()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/geometry/generate",
                files={
                    "image": (
                        "material.png",
                        _png_bytes(),
                        "image/png",
                    )
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["code"] == "generation_failed"
    assert detail["message"].startswith(
        "geometry generation is temporarily unavailable"
    )
    assert "tripo3d: timeout" in detail["message"]
