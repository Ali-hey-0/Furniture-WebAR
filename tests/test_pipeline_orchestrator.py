"""Integration tests for the image-to-manifest orchestration workflow."""

import asyncio
import io
import json
import struct
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings, get_settings
from app.main import app, get_pipeline_orchestrator, get_storage_service
from app.services.storage_service import StorageService
from app.schemas.calibration import OperatorDimensions
from app.schemas.manifest import ConfiguratorManifest, MaterialConfig
from app.services.fallback_geometry import build_fallback_sofa_glb
from app.services.geometry_service import (
    GeometryGenerationError,
    GeometryGenerationResult,
    GeometryGenerator,
    build_minimal_triangle_glb,
)
from app.services.pipeline_orchestrator import (
    PipelineOrchestrator,
    PipelineQAFailure,
)
from app.services.qa_validator import QAGateValidator
from app.services.texture_service import build_fallback_ktx2


def _source_png() -> bytes:
    image = Image.new("RGB", (16, 16), (145, 98, 61))
    output = io.BytesIO()
    image.save(output, format="PNG")
    image.close()
    return output.getvalue()


def _source_jfif() -> bytes:
    image = Image.new("RGB", (16, 16), (145, 98, 61))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=90)
    image.close()
    jfif_bytes = output.getvalue()
    assert jfif_bytes.startswith(b"\xff\xd8\xff")
    assert b"JFIF" in jfif_bytes[:32]
    return jfif_bytes


def _corrupt_jfif() -> bytes:
    return b"not-a-decodable-image"


def _zoned_glb() -> bytes:
    source = build_minimal_triangle_glb()
    json_length, _ = struct.unpack_from("<II", source, 12)
    document = json.loads(
        source[20 : 20 + json_length].decode("utf-8").rstrip(" ")
    )
    document["nodes"][0]["name"] = "zone_body"
    json_payload = json.dumps(
        document, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    json_payload += b" " * ((4 - len(json_payload) % 4) % 4)
    remaining_chunks = source[20 + json_length :]
    json_chunk = (
        struct.pack("<II", len(json_payload), 0x4E4F534A)
        + json_payload
    )
    total_length = 12 + len(json_chunk) + len(remaining_chunks)
    return (
        b"glTF"
        + struct.pack("<II", 2, total_length)
        + json_chunk
        + remaining_chunks
    )


def _external_unzoned_glb() -> bytes:
    source = build_minimal_triangle_glb()
    json_length, _ = struct.unpack_from("<II", source, 12)
    document = json.loads(
        source[20 : 20 + json_length].decode("utf-8").rstrip(" ")
    )
    document["asset"]["generator"] = "External test provider"
    json_payload = json.dumps(
        document, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    json_payload += b" " * ((4 - len(json_payload) % 4) % 4)
    remaining_chunks = source[20 + json_length :]
    json_chunk = (
        struct.pack("<II", len(json_payload), 0x4E4F534A)
        + json_payload
    )
    total_length = 12 + len(json_chunk) + len(remaining_chunks)
    return (
        b"glTF"
        + struct.pack("<II", 2, total_length)
        + json_chunk
        + remaining_chunks
    )


class GeometryStub:
    def __init__(self, events: List[str]) -> None:
        self.events = events

    async def generate_mesh_from_image(self, image_bytes: bytes) -> bytes:
        assert image_bytes.startswith(b"\x89PNG")
        self.events.append("geometry")
        return build_minimal_triangle_glb()


class ExternalGeometryResultStub:
    async def generate_mesh_from_images_result(
        self, source_images: List[bytes]
    ) -> GeometryGenerationResult:
        assert source_images[0].startswith(b"\x89PNG")
        return GeometryGenerationResult(
            glb_bytes=_external_unzoned_glb(),
            provider="remote-test",
            fallback_used=False,
            source_count=len(source_images),
        )


class FailedProviderChainStub:
    async def generate_mesh_from_images_result(
        self, source_images: List[bytes]
    ) -> GeometryGenerationResult:
        assert source_images[0].startswith(b"\x89PNG")
        raise GeometryGenerationError(
            "all configured geometry providers failed",
            (
                "tripo3d: provider returned API error: code=2010; "
                "unsupported parameter",
            ),
        )


class FurnitureGeometryResultStub:
    async def generate_mesh_from_images_result(
        self, source_images: List[bytes]
    ) -> GeometryGenerationResult:
        return GeometryGenerationResult(
            glb_bytes=build_fallback_sofa_glb(),
            provider="operator-test",
            fallback_used=False,
            source_count=len(source_images),
        )


class BlenderStub:
    def __init__(self, events: List[str], zoned: bool = True) -> None:
        self.events = events
        self.zoned = zoned

    async def process_glb(self, input_glb_bytes: bytes) -> bytes:
        assert input_glb_bytes.startswith(b"glTF")
        self.events.append("blender")
        return _zoned_glb() if self.zoned else _external_unzoned_glb()


class QARetryBlenderStub:
    def __init__(self, events: List[str]) -> None:
        self.events = events
        self.calls = 0

    async def process_glb(self, input_glb_bytes: bytes) -> bytes:
        self.calls += 1
        self.events.append("blender_{0}".format(self.calls))
        if self.calls == 1:
            return _external_unzoned_glb()
        return input_glb_bytes


class PassthroughBlenderStub:
    def __init__(self, events: List[str]) -> None:
        self.events = events

    async def process_glb(self, input_glb_bytes: bytes) -> bytes:
        self.events.append("blender")
        return input_glb_bytes


class FailingBlenderStub:
    def __init__(self, events: List[str]) -> None:
        self.events = events

    async def process_glb(self, input_glb_bytes: bytes) -> bytes:
        assert input_glb_bytes.startswith(b"glTF")
        self.events.append("blender_failed")
        raise RuntimeError("synthetic Blender rejection")


class FailingHFGradioClient:
    def __init__(self) -> None:
        self.requests = []  # type: List[Dict[str, Any]]

    def __call__(self, space_id: str, **kwargs: Any) -> Any:
        self.requests.append(
            {
                "stage": "connect",
                "space_id": space_id,
                "kwargs": kwargs,
            }
        )
        return self

    def predict(self, *args: Any, **kwargs: Any) -> str:
        uploaded_file = args[0]
        input_path = Path(uploaded_file["path"])
        self.requests.append(
            {
                "stage": "predict",
                "input_suffix": input_path.suffix,
                "input_bytes": input_path.read_bytes(),
                "api_name": kwargs["api_name"],
            }
        )
        raise RuntimeError("synthetic Space failure")


class MaterialExtractorStub:
    def __init__(self, events: List[str]) -> None:
        self.events = events

    def process_material(
        self,
        image_array: np.ndarray,
        material_category: str,
        target_zone: str,
    ) -> Any:
        assert image_array.shape == (16, 16, 3)
        assert material_category == "fabric"
        assert target_zone in ("body", "legs")
        self.events.append("pbr")
        albedo = np.full((8, 8, 3), (140, 90, 50), dtype=np.uint8)
        normal = np.full((8, 8, 3), (128, 128, 255), dtype=np.uint8)
        orm = np.full((8, 8, 3), (255, 180, 0), dtype=np.uint8)
        return SimpleNamespace(
            albedo_map=albedo,
            normal_map=normal,
            orm_map=orm,
        )


class TextureCompressorStub:
    def __init__(self, events: List[str]) -> None:
        self.events = events
        self.map_types = []  # type: List[str]

    async def compress_pbr_map(
        self, image_bytes: bytes, map_type: str = "albedo"
    ) -> bytes:
        assert image_bytes.startswith(b"\x89PNG")
        self.events.append("compress_{0}".format(map_type))
        self.map_types.append(map_type)
        return build_fallback_ktx2(
            _source_png(),
            width=16,
            height=16,
            map_type=map_type,
        )


class AlwaysFailingTextureCompressor:
    def __init__(self, events: List[str]) -> None:
        self.events = events

    async def compress_pbr_map(
        self, image_bytes: bytes, map_type: str = "albedo"
    ) -> bytes:
        assert image_bytes.startswith(b"\x89PNG")
        self.events.append("compression_failed_{0}".format(map_type))
        raise RuntimeError("synthetic KTX2 encoder failure")


class BudgetAwareTextureCompressor:
    async def compress_pbr_map(
        self, image_bytes: bytes, map_type: str = "albedo"
    ) -> bytes:
        with Image.open(io.BytesIO(image_bytes)) as image:
            width, height = image.size
        return build_fallback_ktx2(
            image_bytes,
            width=width,
            height=height,
            map_type=map_type,
        )


class StorageStub:
    def __init__(self, events: List[str]) -> None:
        self.events = events
        self.uploads = []  # type: List[Dict[str, Any]]

    async def upload_bytes(
        self, data: bytes, destination_key: str, content_type: str
    ) -> str:
        self.events.append("upload")
        self.uploads.append(
            {
                "data": data,
                "key": destination_key,
                "content_type": content_type,
            }
        )
        return "https://assets.example/{0}".format(destination_key)


def _orchestrator(
    events: List[str],
    storage: StorageStub,
    zoned: bool = True,
    max_total_bytes: int = 5 * 1024 * 1024,
) -> PipelineOrchestrator:
    settings = Settings(
        _env_file=None,
        QA_MAX_TOTAL_BYTES=max_total_bytes,
    )
    return PipelineOrchestrator(
        geometry_generator=GeometryStub(events),
        blender_pipeline=BlenderStub(events, zoned=zoned),
        texture_compressor=TextureCompressorStub(events),
        qa_validator=QAGateValidator(settings=settings),
        storage_service=storage,
        material_extractor=MaterialExtractorStub(events),
    )


def test_full_orchestrator_flow_returns_canonical_manifest() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    orchestrator = _orchestrator(events, storage)

    manifest = asyncio.run(orchestrator.process(_source_png()))

    assert isinstance(manifest, ConfiguratorManifest)
    assert len(manifest.model_id) == 32
    assert manifest.geometry_url.endswith("/geometry/model.glb")
    assert set(manifest.zones) == {"zone_body"}
    assert manifest.zones["zone_body"].albedo_url.endswith(
        "/zone_body/albedo.png"
    )
    assert manifest.zones["zone_body"].normal_url.endswith(
        "/zone_body/normal.png"
    )
    assert manifest.zones["zone_body"].orm_url.endswith(
        "/zone_body/orm.png"
    )
    assert manifest.payload_size_mb > 0.0
    assert manifest.payload_size_mb < 5.0
    assert manifest.qa_passed is True
    assert events[:3] == ["geometry", "blender", "pbr"]
    assert len(storage.uploads) == 5
    assert storage.uploads[0]["content_type"] == "model/gltf-binary"
    assert all(
        upload["content_type"] == "image/png"
        for upload in storage.uploads[1:-1]
    )
    assert storage.uploads[-1]["content_type"] == "application/json"
    persisted_manifest = ConfiguratorManifest.model_validate_json(
        storage.uploads[-1]["data"]
    )
    assert persisted_manifest == manifest


def test_operator_dimensions_calibrate_pipeline_and_manifest() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    settings = Settings(_env_file=None, FALLBACK_TO_MOCK=True)
    orchestrator = PipelineOrchestrator(
        geometry_generator=FurnitureGeometryResultStub(),
        blender_pipeline=PassthroughBlenderStub(events),
        texture_compressor=TextureCompressorStub(events),
        qa_validator=QAGateValidator(settings=settings),
        storage_service=storage,
        material_extractor=MaterialExtractorStub(events),
        settings=settings,
    )

    manifest = asyncio.run(
        orchestrator.process_sources(
            [_source_png()],
            operator_dimensions=OperatorDimensions(
                length=220.0,
                width=128.0,
                height=94.0,
                unit="cm",
            ),
        )
    )

    assert manifest.dimensions.width_m == pytest.approx(2.20, rel=0.01)
    assert manifest.dimensions.depth_m == pytest.approx(1.28, rel=0.01)
    assert manifest.dimensions.height_m == pytest.approx(0.94, rel=0.01)
    assert manifest.geometry_provenance is not None
    assert (
        manifest.geometry_provenance.metric_scale_source
        == "operator_dimensions"
    )
    assert manifest.qa_status == "passed"
    assert manifest.scale_qa is not None
    assert manifest.scale_qa.within_tolerance is True
    assert manifest.scale_qa.ground_offset_m == pytest.approx(
        0.0, abs=1.0e-6
    )


def test_manifest_endpoint_returns_persisted_product(
    tmp_path: Path,
) -> None:
    model_id = "persisted-sofa-01"
    manifest = ConfiguratorManifest(
        model_id=model_id,
        geometry_url="https://assets.example/models/sofa.glb",
        dimensions={
            "width_m": 2.2,
            "height_m": 0.86,
            "depth_m": 0.94,
        },
        zones={
            "zone_body": MaterialConfig(
                albedo_url="https://assets.example/maps/albedo.png",
                normal_url="https://assets.example/maps/normal.png",
                orm_url="https://assets.example/maps/orm.png",
            )
        },
        payload_size_mb=1.0,
        qa_passed=True,
    )
    manifest_directory = tmp_path / "manifests"
    manifest_directory.mkdir()
    (manifest_directory / "{0}.json".format(model_id)).write_bytes(
        manifest.model_dump_json().encode("utf-8")
    )
    settings = Settings(
        _env_file=None,
        LOCAL_STORAGE_DIR=str(tmp_path),
        R2_PUBLIC_BASE_URL=None,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_service] = lambda: StorageService(
        settings=settings
    )
    try:
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/pipeline/manifests/{0}".format(model_id)
            )
            invalid_response = client.get(
                "/api/v1/pipeline/manifests/..%2Fsecret"
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert ConfiguratorManifest.model_validate(response.json()) == manifest
    assert invalid_response.status_code in (400, 404)


def test_product_catalog_lists_reusable_qa_manifests(
    tmp_path: Path,
) -> None:
    manifest = ConfiguratorManifest(
        model_id="catalog-sofa-01",
        geometry_url="https://assets.example/models/catalog.glb",
        dimensions={"width_m": 2.2, "height_m": 0.9, "depth_m": 0.95},
        zones={
            "zone_body": MaterialConfig(
                albedo_url="https://assets.example/maps/a.png",
                normal_url="https://assets.example/maps/n.png",
                orm_url="https://assets.example/maps/o.png",
            )
        },
        payload_size_mb=1.0,
        qa_passed=True,
    )
    manifest_dir = tmp_path / "manifests"
    manifest_dir.mkdir()
    path = manifest_dir / "{0}.json".format(manifest.model_id)
    payload = manifest.model_dump_json().encode("utf-8")
    path.write_bytes(payload)
    settings = Settings(
        _env_file=None,
        LOCAL_STORAGE_DIR=str(tmp_path),
        R2_PUBLIC_BASE_URL=None,
    )
    app.dependency_overrides[get_storage_service] = lambda: StorageService(
        settings=settings
    )
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/products?limit=10")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["items"][0]["manifest"]["model_id"] == manifest.model_id


def test_qa_failure_prevents_all_storage_uploads() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    orchestrator = _orchestrator(
        events,
        storage,
        max_total_bytes=1,
    )

    with pytest.raises(PipelineQAFailure, match="aggregate_budget"):
        asyncio.run(orchestrator.process(_source_png()))

    assert storage.uploads == []
    assert "upload" not in events


def test_texture_budget_downsamples_marked_fallback_maps() -> None:
    settings = Settings(_env_file=None, QA_MAX_TOTAL_BYTES=100_000)
    orchestrator = PipelineOrchestrator(
        geometry_generator=SimpleNamespace(),
        blender_pipeline=SimpleNamespace(),
        texture_compressor=BudgetAwareTextureCompressor(),
        qa_validator=SimpleNamespace(),
        storage_service=SimpleNamespace(),
        settings=settings,
    )
    random_map = np.random.default_rng(42).integers(
        0, 256, (512, 512, 3), dtype=np.uint8
    )
    source_bytes = PipelineOrchestrator._array_to_png_bytes(random_map)
    source_zone_maps = {
        "zone_body": {
            "albedo": source_bytes,
            "normal": source_bytes,
            "orm": source_bytes,
        }
    }

    async def scenario() -> Any:
        compressed = await orchestrator._compress_maps(source_zone_maps["zone_body"])
        return await orchestrator._fit_texture_budget(
            build_minimal_triangle_glb(),
            source_zone_maps,
            {"zone_body": compressed},
        )

    _, delivery = asyncio.run(scenario())
    assert orchestrator._payload_size_bytes(
        build_minimal_triangle_glb(), delivery
    ) <= settings.QA_MAX_TOTAL_BYTES


def test_missing_body_zone_is_rejected_before_publication() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    orchestrator = _orchestrator(events, storage, zoned=False)

    with pytest.raises(PipelineQAFailure, match="zone_body"):
        asyncio.run(orchestrator.process(_source_png()))

    assert storage.uploads == []


def test_remote_geometry_rejected_by_qa_uses_explicit_furniture_fallback() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    settings = Settings(_env_file=None, FALLBACK_TO_MOCK=True)
    blender = QARetryBlenderStub(events)
    orchestrator = PipelineOrchestrator(
        geometry_generator=ExternalGeometryResultStub(),
        blender_pipeline=blender,
        texture_compressor=TextureCompressorStub(events),
        qa_validator=QAGateValidator(settings=settings),
        storage_service=storage,
        material_extractor=MaterialExtractorStub(events),
        settings=settings,
    )

    manifest = asyncio.run(orchestrator.process(_source_png()))

    assert manifest.qa_passed
    assert manifest.geometry_provenance is not None
    assert manifest.geometry_provenance.fallback_used is True
    assert manifest.geometry_provenance.provider == "mock"
    assert any(
        "rejected by delivery QA" in error
        for error in manifest.geometry_provenance.provider_errors
    )
    assert set(manifest.zones) == {"zone_body", "zone_legs"}
    assert blender.calls == 2
    assert b"Furniture WebAR offline fallback" in storage.uploads[0]["data"]


def test_failed_provider_chain_uses_furniture_fallback_when_enabled() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    settings = Settings(_env_file=None, FALLBACK_TO_MOCK=True)
    orchestrator = PipelineOrchestrator(
        geometry_generator=FailedProviderChainStub(),
        blender_pipeline=PassthroughBlenderStub(events),
        texture_compressor=TextureCompressorStub(events),
        qa_validator=QAGateValidator(settings=settings),
        storage_service=storage,
        material_extractor=MaterialExtractorStub(events),
        settings=settings,
    )

    manifest = asyncio.run(orchestrator.process(_source_png()))

    assert manifest.qa_passed is True
    assert manifest.geometry_provenance is not None
    assert manifest.geometry_provenance.provider == "mock"
    assert manifest.geometry_provenance.fallback_used is True
    assert manifest.geometry_provenance.provider_errors == [
        "tripo3d: provider returned API error: code=2010; "
        "unsupported parameter"
    ]
    assert b"Furniture WebAR offline fallback" in storage.uploads[0]["data"]


def test_trusted_offline_fixture_is_normalized_before_strict_qa() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    settings = Settings(_env_file=None)
    orchestrator = PipelineOrchestrator(
        geometry_generator=GeometryStub(events),
        blender_pipeline=PassthroughBlenderStub(events),
        texture_compressor=TextureCompressorStub(events),
        qa_validator=QAGateValidator(settings=settings),
        storage_service=storage,
        material_extractor=MaterialExtractorStub(events),
    )

    manifest = asyncio.run(orchestrator.process(_source_png()))

    assert manifest.qa_passed
    geometry_upload = storage.uploads[0]["data"]
    assert b"zone_body" in geometry_upload


def test_pipeline_endpoint_executes_full_flow_and_returns_json() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    orchestrator = _orchestrator(events, storage)
    app.dependency_overrides[get_pipeline_orchestrator] = (
        lambda: orchestrator
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/pipeline/process?sync=true",
                files={
                    "image": (
                        "sofa.png",
                        _source_png(),
                        "image/png",
                    )
                },
                data={"material_category": "fabric"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["model_id"]) == 32
    assert payload["geometry_url"].startswith("https://assets.example/")
    assert set(payload["zones"]) == {"zone_body"}
    assert payload["qa_passed"] is True
    assert payload["payload_size_mb"] < 5.0
    assert len(storage.uploads) == 5


def test_products_endpoint_accepts_operator_dimensions() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    settings = Settings(_env_file=None, FALLBACK_TO_MOCK=True)
    orchestrator = PipelineOrchestrator(
        geometry_generator=FurnitureGeometryResultStub(),
        blender_pipeline=PassthroughBlenderStub(events),
        texture_compressor=TextureCompressorStub(events),
        qa_validator=QAGateValidator(settings=settings),
        storage_service=storage,
        material_extractor=MaterialExtractorStub(events),
        settings=settings,
    )
    app.dependency_overrides[get_pipeline_orchestrator] = (
        lambda: orchestrator
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/products?sync=true",
                files={
                    "image": (
                        "sofa.png",
                        _source_png(),
                        "image/png",
                    )
                },
                data={
                    "dimensions": json.dumps(
                        {
                            "length": 220,
                            "width": 128,
                            "height": 94,
                            "unit": "cm",
                        }
                    )
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert payload["dimensions"] == {
        "width_m": 2.2,
        "height_m": 0.94,
        "depth_m": 1.28,
    }
    assert payload["qa_status"] == "passed"
    assert payload["scale_qa"]["within_tolerance"] is True
    assert payload["scale_qa"]["ground_offset_m"] == pytest.approx(0.0)


def test_pipeline_endpoint_returns_202_and_can_be_polled() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    orchestrator = _orchestrator(events, storage)
    app.dependency_overrides[get_pipeline_orchestrator] = (
        lambda: orchestrator
    )
    try:
        with TestClient(app) as client:
            accepted = client.post(
                "/api/v1/pipeline/process",
                files={
                    "image": (
                        "sofa.png",
                        _source_png(),
                        "image/png",
                    )
                },
            )
            assert accepted.status_code == 202
            accepted_payload = accepted.json()
            assert accepted_payload["status"] == "processing"
            assert accepted_payload["job_id"].startswith("job_")

            job_payload = None
            for _ in range(100):
                job_response = client.get(
                    "/api/v1/pipeline/jobs/{0}".format(
                        accepted_payload["job_id"]
                    )
                )
                assert job_response.status_code == 200
                job_payload = job_response.json()
                if job_payload["status"] != "processing":
                    break
                time.sleep(0.01)
    finally:
        app.dependency_overrides.clear()

    assert job_payload is not None
    assert job_payload["status"] == "completed"
    assert job_payload["progress"]["percent"] == 100
    assert job_payload["manifest"]["qa_passed"] is True
    assert job_payload["error"] is None


class FailingAsyncOrchestratorStub:
    async def process_sources(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise RuntimeError("synthetic job failure")


def test_pipeline_job_reports_failed_status_without_500() -> None:
    app.dependency_overrides[get_pipeline_orchestrator] = (
        lambda: FailingAsyncOrchestratorStub()
    )
    try:
        with TestClient(app) as client:
            accepted = client.post(
                "/api/v1/pipeline/process",
                files={
                    "image": (
                        "sofa.png",
                        _source_png(),
                        "image/png",
                    )
                },
            )
            assert accepted.status_code == 202
            job_id = accepted.json()["job_id"]
            result = None
            for _ in range(100):
                response = client.get(
                    "/api/v1/pipeline/jobs/{0}".format(job_id)
                )
                result = response.json()
                if result["status"] != "processing":
                    break
                time.sleep(0.01)
    finally:
        app.dependency_overrides.clear()

    assert result is not None
    assert result["status"] == "failed"
    assert result["manifest"] is None
    assert "RuntimeError" in result["error"]


def test_production_dimension_gate_rejects_uncalibrated_upload() -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        ENVIRONMENT="production",
        REQUIRE_OPERATOR_DIMENSIONS=True,
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/pipeline/process",
                files={
                    "image": (
                        "chair.png",
                        _source_png(),
                        "image/png",
                    )
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "qa_failed"


def test_pipeline_endpoint_accepts_repeated_multiview_files() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    orchestrator = _orchestrator(events, storage)
    app.dependency_overrides[get_pipeline_orchestrator] = (
        lambda: orchestrator
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/pipeline/process?sync=true",
                files=[
                    (
                        "files",
                        ("front.png", _source_png(), "image/png"),
                    ),
                    (
                        "files",
                        ("side.png", _source_png(), "image/png"),
                    ),
                ],
                data={"material_category": "fabric"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert payload["geometry_provenance"]["source_count"] == 2
    assert payload["geometry_provenance"]["fallback_used"] is True
    assert payload["dimensions"]["width_m"] == pytest.approx(1.0)


def test_jfif_pipeline_returns_manifest_when_hf_and_blender_fail() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    hf_client = FailingHFGradioClient()
    settings = Settings(
        _env_file=None,
        HUGGINGFACE_API_TOKEN="hf-test-token",
        HUGGINGFACE_API_URL="https://hf.example/models/image-to-3d",
        FALLBACK_TO_MOCK=True,
    )
    orchestrator = PipelineOrchestrator(
        geometry_generator=GeometryGenerator(
            settings=settings,
            gradio_client_factory=hf_client,
            gradio_file_handler=lambda path: {"path": path},
        ),
        blender_pipeline=FailingBlenderStub(events),
        texture_compressor=TextureCompressorStub(events),
        qa_validator=QAGateValidator(settings=settings),
        storage_service=storage,
        material_extractor=MaterialExtractorStub(events),
    )
    app.dependency_overrides[get_pipeline_orchestrator] = (
        lambda: orchestrator
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/pipeline/process?sync=true",
                files={
                    "image": (
                        "sofa.jfif",
                        _source_jfif(),
                        "image/jfif",
                    )
                },
                data={"material_category": "fabric"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert ConfiguratorManifest.model_validate(payload).qa_passed
    assert set(payload["zones"]) == {"zone_body", "zone_legs"}
    assert payload["dimensions"] == {
        "width_m": 2.2,
        "height_m": 1.28,
        "depth_m": 0.94,
    }
    assert payload["geometry_provenance"]["fallback_used"] is True
    assert len(storage.uploads) == 8
    assert events[0] == "blender_failed"
    assert len(hf_client.requests) == 2
    assert hf_client.requests[0]["kwargs"]["hf_token"] == "hf-test-token"
    assert hf_client.requests[1]["input_suffix"] == ".jpg"
    assert b"JFIF" in hf_client.requests[1]["input_bytes"][:32]


def test_corrupt_image_uses_procedural_and_direct_ktx2_fallbacks() -> None:
    events = []  # type: List[str]
    storage = StorageStub(events)
    settings = Settings(
        _env_file=None,
        TRIPO3D_API_KEY=None,
        HUGGINGFACE_API_TOKEN=None,
        FALLBACK_TO_MOCK=True,
    )
    orchestrator = PipelineOrchestrator(
        geometry_generator=GeometryGenerator(settings=settings),
        blender_pipeline=PassthroughBlenderStub(events),
        texture_compressor=AlwaysFailingTextureCompressor(events),
        qa_validator=QAGateValidator(settings=settings),
        storage_service=storage,
        material_extractor=MaterialExtractorStub(events),
        settings=settings,
    )
    app.dependency_overrides[get_pipeline_orchestrator] = (
        lambda: orchestrator
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/pipeline/process?sync=true",
                files={
                    "image": (
                        "corrupt.jfif",
                        _corrupt_jfif(),
                        "image/jfif",
                    )
                },
                data={"material_category": "fabric"},
            )
    finally:
        app.dependency_overrides.clear()
        asyncio.run(orchestrator.geometry_generator.aclose())

    assert response.status_code == 200
    manifest = ConfiguratorManifest.model_validate(response.json())
    assert manifest.qa_passed
    assert manifest.zones["zone_body"].albedo_url.endswith(
        "/zone_body/albedo.png"
    )
    assert manifest.zones["zone_body"].normal_url.endswith(
        "/zone_body/normal.png"
    )
    assert manifest.zones["zone_body"].orm_url.endswith(
        "/zone_body/orm.png"
    )
    assert "pbr" not in events
    assert any(
        event.startswith("compression_failed_") for event in events
    )
    assert set(manifest.zones) == {"zone_body", "zone_legs"}
    assert len(storage.uploads) == 8
    for texture_upload in storage.uploads[1:-1]:
        assert texture_upload["content_type"] == "image/png"
        assert texture_upload["data"].startswith(b"\x89PNG\r\n\x1a\n")


class QAFailingOrchestratorStub:
    async def process(
        self, image_bytes: bytes, material_category: str = "fabric"
    ) -> ConfiguratorManifest:
        del image_bytes, material_category
        raise PipelineQAFailure(["geometry: missing zone_body"])


def test_pipeline_endpoint_maps_qa_failure_to_structured_422() -> None:
    app.dependency_overrides[get_pipeline_orchestrator] = (
        lambda: QAFailingOrchestratorStub()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/pipeline/process?sync=true",
                files={
                    "image": (
                        "sofa.png",
                        _source_png(),
                        "image/png",
                    )
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "qa_failed"


def test_manifest_rejects_missing_body_material() -> None:
    with pytest.raises(ValueError, match="zone_body"):
        ConfiguratorManifest(
            model_id="model-1234",
            geometry_url="https://assets.example/model.glb",
            zones={
                "zone_legs": MaterialConfig(
                    albedo_url="https://assets.example/albedo.ktx2",
                    normal_url="https://assets.example/normal.ktx2",
                    orm_url="https://assets.example/orm.ktx2",
                )
            },
            payload_size_mb=1.0,
            qa_passed=True,
        )
