"""Tests for immutable material baking and the WebAR publish endpoint."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi.testclient import TestClient
from pygltflib import GLTF2

from app.config import Settings
from app.schemas.ar_bake import BakeConfiguredAssetRequest
from app.main import app, get_material_bake_service
from app.schemas.manifest import ConfiguratorManifest, MaterialConfig
from app.services.ar_export_service import ARExportResult
from app.services.material_bake_service import MaterialBakeService
from app.services.storage_service import StorageService
from app.services.geometry_service import FALLBACK_GLB_PATH


PROJECT_ROOT = Path(__file__).resolve().parent.parent
FALLBACK_USDZ = PROJECT_ROOT / "app" / "fixtures" / "fallback_sofa.usdz"


class ExportStub:
    async def export_glb(self, glb_bytes: bytes) -> ARExportResult:
        assert glb_bytes.startswith(b"glTF")
        return ARExportResult(
            data=FALLBACK_USDZ.read_bytes(),
            fallback_used=False,
        )


def _manifest(model_id: str) -> ConfiguratorManifest:
    return ConfiguratorManifest(
        model_id=model_id,
        geometry_url="http://localhost:8000/static/models/{0}/geometry/model.glb".format(
            model_id
        ),
        dimensions={
            "width_m": 2.2,
            "height_m": 1.28,
            "depth_m": 0.94,
        },
        zones={
            "zone_body": MaterialConfig(
                albedo_url="http://localhost:8000/static/maps/body.png",
                normal_url="http://localhost:8000/static/maps/normal.png",
                orm_url="http://localhost:8000/static/maps/orm.png",
            ),
            "zone_legs": MaterialConfig(
                albedo_url="http://localhost:8000/static/maps/legs.png",
                normal_url="http://localhost:8000/static/maps/normal.png",
                orm_url="http://localhost:8000/static/maps/orm.png",
            ),
        },
        payload_size_mb=0.02,
        qa_passed=True,
    )


def _service(tmp_path: Path) -> Any:
    settings = Settings(
        _env_file=None,
        LOCAL_STORAGE_DIR=str(tmp_path),
        LOCAL_STORAGE_BASE_URL="http://localhost:8000/static",
        STORAGE_BACKEND="local",
        AR_BAKE_ALLOWED_ASSET_ORIGINS="http://localhost:3000",
    )
    storage = StorageService(settings=settings)
    return settings, storage, MaterialBakeService(
        storage_service=storage,
        ar_export_service=ExportStub(),
        settings=settings,
    )


def test_color_bake_creates_content_addressed_glb_and_usdz() -> None:
    with TemporaryDirectory() as temporary_directory:
        settings, storage, service = _service(Path(temporary_directory))
        model_id = "source-model-01"
        manifest = _manifest(model_id)

        async def scenario():
            await storage.upload_bytes(
                FALLBACK_GLB_PATH.read_bytes(),
                "models/{0}/geometry/model.glb".format(model_id),
                "model/gltf-binary",
            )
            await storage.upload_bytes(
                manifest.model_dump_json().encode("utf-8"),
                "manifests/{0}.json".format(model_id),
                "application/json",
            )
            return await service.bake(
                BakeConfiguredAssetRequest.model_validate(
                    {
                        "model_id": model_id,
                        "zones": {
                            "zone_body": {"color": "#d14f3f"},
                            "zone_legs": {"color": "#21160f"},
                        },
                    }
                )
            )

        result = asyncio.run(scenario())

        assert result.model_id.startswith("baked_")
        assert result.geometry_url.endswith(
            "/models/{0}.glb".format(result.model_id)
        )
        assert result.usdz_url is not None
        assert result.manifest.model_id == result.model_id
        baked_path = (
            settings.LOCAL_STORAGE_DIR
            + "/models/{0}.glb".format(result.model_id)
        )
        baked = Path(baked_path).read_bytes()
        parsed = GLTF2.load_from_bytes(baked)
        assert len(parsed.materials) >= 2
        assert any(
            material.name == "zone_body_configured"
            for material in parsed.materials
        )
        assert any(
            material.pbrMetallicRoughness.baseColorFactor[:3]
            == [
                0xD1 / 255.0,
                0x4F / 255.0,
                0x3F / 255.0,
            ]
            for material in parsed.materials
            if material.pbrMetallicRoughness is not None
        )


def test_bake_endpoint_returns_manifest_and_urls() -> None:
    with TemporaryDirectory() as temporary_directory:
        _settings_value, storage, service = _service(
            Path(temporary_directory)
        )
        model_id = "source-model-02"
        manifest = _manifest(model_id)

        async def prepare() -> None:
            await storage.upload_bytes(
                FALLBACK_GLB_PATH.read_bytes(),
                "models/{0}/geometry/model.glb".format(model_id),
                "model/gltf-binary",
            )
            await storage.upload_bytes(
                manifest.model_dump_json().encode("utf-8"),
                "manifests/{0}.json".format(model_id),
                "application/json",
            )

        asyncio.run(prepare())
        app.dependency_overrides[get_material_bake_service] = (
            lambda: service
        )
        try:
            with TestClient(app) as client:
                response = client.post(
                    "/api/v1/ar/bake-configured-asset",
                    json={
                        "model_id": model_id,
                        "zones": {"zone_body": {"color": "#336699"}},
                    },
                )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        payload = response.json()
        assert payload["model_id"].startswith("baked_")
        assert payload["manifest"]["qa_passed"] is True
        assert payload["geometry_url"].endswith(".glb")
        assert payload["usdz_url"].endswith(".usdz")
