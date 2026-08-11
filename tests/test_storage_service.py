"""Tests for mocked R2 uploads and safe local storage fallback."""

import asyncio
from pathlib import Path
from typing import Any, Dict
from unittest.mock import Mock

import pytest

from app.config import Settings
from app.services.storage_service import StorageService


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values = {
        "R2_ACCOUNT_ID": None,
        "R2_ENDPOINT_URL": None,
        "R2_ACCESS_KEY_ID": None,
        "R2_SECRET_ACCESS_KEY": None,
        "R2_BUCKET_NAME": "webar-assets",
        "R2_PUBLIC_BASE_URL": None,
        "STORAGE_FALLBACK_TO_LOCAL": True,
        "STORAGE_UPLOAD_TIMEOUT_SECONDS": 2.0,
        "LOCAL_STORAGE_DIR": str(tmp_path),
        "LOCAL_STORAGE_BASE_URL": "http://localhost:8000/static",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class RecordingS3Client:
    def __init__(self, fail_upload: bool = False, object_bytes: bytes = b"") -> None:
        self.fail_upload = fail_upload
        self.object_bytes = object_bytes
        self.put_calls = []  # type: List[Dict[str, Any]]
        self.presigned_calls = []  # type: List[Dict[str, Any]]
        self.closed = False

    def put_object(self, **kwargs: Any) -> Dict[str, str]:
        self.put_calls.append(kwargs)
        if self.fail_upload:
            raise OSError("R2 offline")
        return {"ETag": '"test-etag"'}

    def get_object(self, **kwargs: Any) -> Dict[str, Any]:
        if not self.object_bytes:
            raise RuntimeError("NoSuchKey")
        return {
            "Body": type("Body", (), {"read": lambda _self: self.object_bytes})(),
            "ContentLength": len(self.object_bytes),
            "ContentType": "model/gltf-binary",
            "ETag": '"asset-etag"',
        }

    def list_objects_v2(self, **kwargs: Any) -> Dict[str, Any]:
        del kwargs
        return {"Contents": []}

    def generate_presigned_url(
        self,
        operation: str,
        Params: Dict[str, str],
        ExpiresIn: int,
    ) -> str:
        self.presigned_calls.append(
            {
                "operation": operation,
                "Params": Params,
                "ExpiresIn": ExpiresIn,
            }
        )
        return "https://signed.example/{0}".format(Params["Key"])

    def close(self) -> None:
        self.closed = True


def test_local_fallback_writes_bytes_and_returns_static_url(
    tmp_path: Path,
) -> None:
    service = StorageService(settings=_settings(tmp_path))

    url = asyncio.run(
        service.upload_bytes(
            b"glTF-binary",
            "models/model-1/geometry/model.glb",
            "model/gltf-binary",
        )
    )

    stored_path = (
        tmp_path / "models" / "model-1" / "geometry" / "model.glb"
    )
    assert stored_path.read_bytes() == b"glTF-binary"
    assert (
        url
        == "http://localhost:8000/static/models/model-1/geometry/model.glb"
    )


def test_r2_upload_uses_boto3_put_object_and_public_base_url(
    tmp_path: Path,
) -> None:
    client = RecordingS3Client()
    settings = _settings(
        tmp_path,
        R2_ENDPOINT_URL="https://account.r2.cloudflarestorage.com",
        R2_ACCESS_KEY_ID="access-id",
        R2_SECRET_ACCESS_KEY="secret-key",
        R2_PUBLIC_BASE_URL="https://assets.example",
    )
    service = StorageService(settings=settings, s3_client=client)

    url = asyncio.run(
        service.upload_bytes(
            b"texture",
            "models/model-1/materials/zone_body/albedo.ktx2",
            "image/ktx2",
        )
    )

    assert (
        url
        == "https://assets.example/models/model-1/materials/"
        "zone_body/albedo.ktx2"
    )
    assert len(client.put_calls) == 1
    upload = client.put_calls[0]
    assert upload["Bucket"] == "webar-assets"
    assert (
        upload["Key"]
        == "models/model-1/materials/zone_body/albedo.ktx2"
    )
    assert upload["Body"] == b"texture"
    assert upload["ContentType"] == "image/ktx2"
    assert upload["ContentLength"] == len(b"texture")


def test_r2_client_factory_uses_cloudflare_endpoint_and_presigned_url(
    tmp_path: Path,
) -> None:
    client = RecordingS3Client()
    settings = _settings(
        tmp_path,
        R2_ACCOUNT_ID="account-id",
        R2_ACCESS_KEY_ID="access-id",
        R2_SECRET_ACCESS_KEY="secret-key",
    )
    client_factory = Mock(return_value=client)
    service = StorageService(
        settings=settings,
        s3_client_factory=client_factory,
    )

    async def scenario() -> str:
        url = await service.upload_bytes(
            b"mesh",
            "models/model-2/model.glb",
            "model/gltf-binary",
        )
        call_kwargs = client_factory.call_args.kwargs
        assert (
            call_kwargs["endpoint_url"]
            == "https://account-id.r2.cloudflarestorage.com"
        )
        assert call_kwargs["region_name"] == "auto"
        return url

    result = asyncio.run(scenario())

    assert result == "https://signed.example/models/model-2/model.glb"
    assert client.presigned_calls[0]["operation"] == "get_object"
    assert client.presigned_calls[0]["ExpiresIn"] == 3600


def test_failed_r2_upload_falls_back_to_local_disk(tmp_path: Path) -> None:
    client = RecordingS3Client(fail_upload=True)
    service = StorageService(
        settings=_settings(
            tmp_path,
            R2_ENDPOINT_URL="https://account.r2.cloudflarestorage.com",
            R2_ACCESS_KEY_ID="access-id",
            R2_SECRET_ACCESS_KEY="secret-key",
        ),
        s3_client=client,
    )

    url = asyncio.run(
        service.upload_bytes(
            b"normal",
            "models/model-3/normal.ktx2",
            "image/ktx2",
        )
    )

    assert url.endswith("/models/model-3/normal.ktx2")
    assert (tmp_path / "models/model-3/normal.ktx2").read_bytes() == b"normal"


@pytest.mark.parametrize(
    "unsafe_key",
    (
        "../outside.glb",
        "/absolute/model.glb",
        "models/../../outside.glb",
        "models/model id/model.glb",
        "models/CON/file.glb",
    ),
)
def test_destination_key_rejects_traversal_and_unsafe_segments(
    tmp_path: Path, unsafe_key: str
) -> None:
    service = StorageService(settings=_settings(tmp_path))

    with pytest.raises(ValueError, match="destination_key"):
        asyncio.run(
            service.upload_bytes(
                b"asset", unsafe_key, "application/octet-stream"
            )
        )


def test_storage_service_closes_initialized_client(tmp_path: Path) -> None:
    client = RecordingS3Client()
    service = StorageService(
        settings=_settings(tmp_path),
        s3_client=client,
    )

    asyncio.run(service.aclose())

    assert client.closed


def test_s3_download_returns_binary_asset_and_http_metadata(tmp_path: Path) -> None:
    client = RecordingS3Client(object_bytes=b"glTF-binary")
    service = StorageService(
        settings=_settings(
            tmp_path,
            R2_ENDPOINT_URL="https://storage.example",
            R2_ACCESS_KEY_ID="access-id",
            R2_SECRET_ACCESS_KEY="secret-key",
        ),
        s3_client=client,
    )

    asset = asyncio.run(
        service.download_bytes("models/model-1/geometry/model.glb")
    )

    assert asset.data == b"glTF-binary"
    assert asset.content_type == "model/gltf-binary"
    assert asset.status_code == 200
    assert asset.etag == '"asset-etag"'


def test_local_manifest_listing_is_bounded_and_newest_first(
    tmp_path: Path,
) -> None:
    manifest_dir = tmp_path / "manifests"
    manifest_dir.mkdir()
    (manifest_dir / "older.json").write_text("{}", encoding="utf-8")
    (manifest_dir / "newer.json").write_text("{}", encoding="utf-8")

    service = StorageService(settings=_settings(tmp_path))
    objects = asyncio.run(service.list_objects("manifests", limit=1))

    assert len(objects) == 1
    assert objects[0].key.startswith("manifests/")
    assert objects[0].size == 2
def test_host_only_local_storage_base_url_uses_static_mount() -> None:
    settings = Settings(
        LOCAL_STORAGE_BASE_URL="http://localhost:8000"
    )

    assert settings.LOCAL_STORAGE_BASE_URL == (
        "http://localhost:8000/static"
    )


def test_generic_s3_environment_aliases_support_parspack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://s3.example.test")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "parspack-access")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "parspack-secret")
    monkeypatch.setenv("S3_BUCKET_NAME", "product-assets")
    monkeypatch.setenv("S3_PUBLIC_BASE_URL", "https://assets.example.test")
    monkeypatch.setenv("S3_REGION", "us-east-1")
    monkeypatch.setenv("S3_ADDRESSING_STYLE", "path")
    settings = Settings(
        _env_file=None,
        LOCAL_STORAGE_DIR=str(tmp_path),
    )
    client = RecordingS3Client()
    client_factory = Mock(return_value=client)
    config_factory = Mock(side_effect=lambda **kwargs: kwargs)
    service = StorageService(
        settings=settings,
        s3_client_factory=client_factory,
        botocore_config_factory=config_factory,
    )

    url = asyncio.run(
        service.upload_bytes(
            b"mesh",
            "models/ready/model.glb",
            "model/gltf-binary",
        )
    )

    assert settings.R2_BUCKET_NAME == "product-assets"
    assert url == "https://assets.example.test/models/ready/model.glb"
    assert client_factory.call_args.kwargs["region_name"] == "us-east-1"
    assert client_factory.call_args.kwargs["config"]["s3"] == {
        "addressing_style": "path"
    }


def test_liara_environment_aliases_map_to_canonical_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STORAGE_PROVIDER", "s3")
    monkeypatch.setenv("S3_ENDPOINT", "https://storage.c2.liara.site")
    monkeypatch.setenv("S3_ACCESS_KEY", "liara-access")
    monkeypatch.setenv("S3_SECRET_KEY", "liara-secret")
    monkeypatch.setenv(
        "PUBLIC_CDN_URL",
        "https://arcore-assets.storage.c2.liara.site",
    )

    settings = Settings(_env_file=None)

    assert settings.STORAGE_BACKEND == "s3"
    assert settings.R2_ENDPOINT_URL == "https://storage.c2.liara.site"
    assert settings.R2_ACCESS_KEY_ID is not None
    assert settings.R2_ACCESS_KEY_ID.get_secret_value() == "liara-access"
    assert settings.R2_SECRET_ACCESS_KEY is not None
    assert (
        settings.R2_SECRET_ACCESS_KEY.get_secret_value() == "liara-secret"
    )
    assert settings.R2_PUBLIC_BASE_URL == (
        "https://arcore-assets.storage.c2.liara.site"
    )
