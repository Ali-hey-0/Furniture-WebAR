"""Tests for KTX2 compression commands, fallbacks, and the REST endpoint."""

import asyncio
import io
from pathlib import Path
from typing import Any, Tuple
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import app, get_texture_compressor
from app.services.texture_service import (
    KTX2CompressionService,
    KTX2_IDENTIFIER,
    TextureCompressionError,
    TextureCompressionTimeoutError,
    build_fallback_ktx2,
    extract_fallback_png,
    is_fallback_ktx2,
    validate_ktx2,
)


def _png_bytes(width: int = 32, height: int = 24) -> bytes:
    image = Image.new("RGB", (width, height), (132, 87, 54))
    for x_position in range(width):
        image.putpixel(
            (x_position, height // 2),
            (x_position % 256, 120, 200),
        )
    output = io.BytesIO()
    image.save(output, format="PNG")
    image.close()
    return output.getvalue()


def _jfif_bytes(width: int = 32, height: int = 24) -> bytes:
    image = Image.new("RGB", (width, height), (132, 87, 54))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=92)
    image.close()
    result = output.getvalue()
    assert b"JFIF" in result[:32]
    return result


def _valid_ktx2(map_type: str = "albedo") -> bytes:
    return build_fallback_ktx2(
        _png_bytes(4, 4),
        width=4,
        height=4,
        map_type=map_type,
    )


def test_marked_fallback_png_can_be_extracted_for_web_delivery() -> None:
    source_png = _png_bytes(4, 4)
    fallback = build_fallback_ktx2(
        source_png,
        width=4,
        height=4,
        map_type="albedo",
    )

    assert extract_fallback_png(fallback) == source_png


def _settings(**overrides: Any) -> Settings:
    values = {
        "TOKTX_PATH": "toktx-test",
        "BASISU_PATH": "basisu-test",
        "KTX2_FALLBACK_TO_PNG": True,
        "KTX2_PROCESS_TIMEOUT_SECONDS": 1.0,
        "KTX2_MAX_OUTPUT_BYTES": 5 * 1024 * 1024,
        "MAX_TEXTURE_SIZE": 2048,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


class CompletedProcess:
    def __init__(
        self,
        stdout: bytes = b"compression complete",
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


@pytest.mark.parametrize(
    ("map_type", "transfer_function", "quality", "has_normalize"),
    (
        ("albedo", "srgb", "3", False),
        ("normal", "linear", "4", True),
        ("orm", "linear", "4", False),
    ),
)
def test_toktx_command_uses_uastc_mipmaps_and_map_specific_flags(
    map_type: str,
    transfer_function: str,
    quality: str,
    has_normalize: bool,
) -> None:
    service = KTX2CompressionService(settings=_settings())

    command = service.build_toktx_command(
        Path("source.png"), Path("output.ktx2"), map_type
    )

    assert command[0] == "toktx-test"
    assert command[command.index("--encode") + 1] == "uastc"
    assert command[command.index("--uastc_quality") + 1] == quality
    assert command[command.index("--zcmp") + 1] == "9"
    assert "--genmipmap" in command
    assert (
        command[command.index("--assign_oetf") + 1]
        == transfer_function
    )
    assert ("--normalize" in command) is has_normalize
    assert command[-2:] == ("output.ktx2", "source.png")


@pytest.mark.parametrize(
    ("map_type", "quality", "is_linear"),
    (
        ("albedo", "3", False),
        ("normal", "4", True),
        ("orm", "4", True),
    ),
)
def test_basisu_command_uses_ktx2_uastc_and_linear_data_maps(
    map_type: str, quality: str, is_linear: bool
) -> None:
    service = KTX2CompressionService(settings=_settings())

    command = service.build_basisu_command(
        Path("source.png"), Path("output.ktx2"), map_type
    )

    assert command[0] == "basisu-test"
    assert "-ktx2" in command
    assert "-uastc" in command
    assert "-mipmap" in command
    assert command[command.index("-uastc_level") + 1] == quality
    assert ("-linear" in command) is is_linear
    assert command[command.index("-output_file") + 1] == "output.ktx2"
    assert command[-1] == "source.png"


def test_successful_toktx_subprocess_returns_valid_binary() -> None:
    expected_ktx2 = _valid_ktx2("normal")
    observed_arguments = []  # type: List[str]

    async def fake_create_subprocess_exec(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del kwargs
        observed_arguments.extend(arguments)
        Path(arguments[-2]).write_bytes(expected_ktx2)
        return CompletedProcess()

    async def scenario() -> bytes:
        service = KTX2CompressionService(settings=_settings())
        with patch(
            "app.services.texture_service.asyncio.create_subprocess_exec",
            new=fake_create_subprocess_exec,
        ):
            return await service.compress_pbr_map(
                _png_bytes(), map_type="normal"
            )

    result = asyncio.run(scenario())

    assert result == expected_ktx2
    assert observed_arguments[0] == "toktx-test"
    validate_ktx2(result)


def test_missing_toktx_fails_over_to_basisu() -> None:
    expected_ktx2 = _valid_ktx2("orm")
    attempted_executables = []  # type: List[str]

    async def fake_create_subprocess_exec(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del kwargs
        attempted_executables.append(arguments[0])
        if arguments[0] == "toktx-test":
            raise FileNotFoundError("toktx-test")
        output_index = arguments.index("-output_file") + 1
        Path(arguments[output_index]).write_bytes(expected_ktx2)
        return CompletedProcess()

    async def scenario() -> bytes:
        service = KTX2CompressionService(settings=_settings())
        with patch(
            "app.services.texture_service.asyncio.create_subprocess_exec",
            new=fake_create_subprocess_exec,
        ):
            return await service.compress_pbr_map(
                _png_bytes(), map_type="orm"
            )

    result = asyncio.run(scenario())

    assert result == expected_ktx2
    assert attempted_executables == ["toktx-test", "basisu-test"]


def test_missing_encoders_return_marked_size_bounded_fallback() -> None:
    async def missing_binary(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del arguments, kwargs
        raise FileNotFoundError("encoder not installed")

    async def scenario() -> bytes:
        service = KTX2CompressionService(settings=_settings())
        with patch(
            "app.services.texture_service.asyncio.create_subprocess_exec",
            new=missing_binary,
        ):
            return await service.compress_pbr_map(
                _png_bytes(128, 64), map_type="albedo"
            )

    result = asyncio.run(scenario())

    assert result.startswith(KTX2_IDENTIFIER)
    assert is_fallback_ktx2(result)
    assert len(result) <= 5 * 1024 * 1024
    assert b"\x89PNG\r\n\x1a\n" in result
    validate_ktx2(result)


def test_jfif_bytes_are_normalized_before_compression() -> None:
    async def missing_binary(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del arguments, kwargs
        raise FileNotFoundError("encoder not installed")

    async def scenario() -> bytes:
        service = KTX2CompressionService(settings=_settings())
        with patch(
            "app.services.texture_service.asyncio.create_subprocess_exec",
            new=missing_binary,
        ):
            return await service.compress_pbr_map(
                _jfif_bytes(), map_type="albedo"
            )

    result = asyncio.run(scenario())

    assert is_fallback_ktx2(result)
    validate_ktx2(result)


def test_missing_encoders_raise_when_fallback_is_disabled() -> None:
    async def missing_binary(
        *arguments: str, **kwargs: Any
    ) -> CompletedProcess:
        del arguments, kwargs
        raise FileNotFoundError("encoder not installed")

    async def scenario() -> None:
        service = KTX2CompressionService(
            settings=_settings(KTX2_FALLBACK_TO_PNG=False)
        )
        with patch(
            "app.services.texture_service.asyncio.create_subprocess_exec",
            new=missing_binary,
        ):
            await service.compress_pbr_map(_png_bytes())

    with pytest.raises(TextureCompressionError, match="fallback is disabled"):
        asyncio.run(scenario())


def test_encoder_timeout_kills_process_and_raises_timeout_error() -> None:
    process = HangingProcess()

    async def hanging_encoder(
        *arguments: str, **kwargs: Any
    ) -> HangingProcess:
        del arguments, kwargs
        return process

    async def scenario() -> None:
        service = KTX2CompressionService(
            settings=_settings(),
            process_timeout_seconds=0.01,
        )
        with patch(
            "app.services.texture_service.asyncio.create_subprocess_exec",
            new=hanging_encoder,
        ):
            await service.compress_pbr_map(_png_bytes())

    with pytest.raises(TextureCompressionTimeoutError, match="exceeded"):
        asyncio.run(scenario())
    assert process.killed


@pytest.mark.parametrize("invalid_map_type", ("height", "", "generic"))
def test_invalid_map_types_are_rejected(invalid_map_type: str) -> None:
    service = KTX2CompressionService(settings=_settings())

    with pytest.raises(ValueError, match="map_type"):
        asyncio.run(
            service.compress_pbr_map(
                _png_bytes(), map_type=invalid_map_type
            )
        )


def test_corrupt_input_image_is_rejected_before_encoder_launch() -> None:
    service = KTX2CompressionService(settings=_settings())

    with pytest.raises(ValueError, match="valid PNG"):
        asyncio.run(service.compress_pbr_map(b"not-an-image"))


class SuccessfulTextureCompressorStub:
    async def compress_pbr_map(
        self, image_bytes: bytes, map_type: str = "albedo"
    ) -> bytes:
        assert image_bytes.startswith(b"\x89PNG")
        return _valid_ktx2(map_type)


class FailingTextureCompressorStub:
    async def compress_pbr_map(
        self, image_bytes: bytes, map_type: str = "albedo"
    ) -> bytes:
        del image_bytes, map_type
        raise TextureCompressionError("encoder failure")


class TimeoutTextureCompressorStub:
    async def compress_pbr_map(
        self, image_bytes: bytes, map_type: str = "albedo"
    ) -> bytes:
        del image_bytes, map_type
        raise TextureCompressionTimeoutError("timeout")


def test_compress_endpoint_returns_ktx2_binary() -> None:
    app.dependency_overrides[get_texture_compressor] = (
        lambda: SuccessfulTextureCompressorStub()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/textures/compress",
                files={
                    "file": (
                        "fabric.png",
                        _png_bytes(),
                        "image/png",
                    )
                },
                data={"map_type": "orm"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert "orm.png" in response.headers["content-disposition"]
    assert response.headers["x-ktx2-fallback"] == "png"
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")


def test_compress_endpoint_rejects_unsupported_media_type() -> None:
    app.dependency_overrides[get_texture_compressor] = (
        lambda: SuccessfulTextureCompressorStub()
    )
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/textures/compress",
                files={"file": ("texture.txt", b"not-image", "text/plain")},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "unsupported_media_type"


@pytest.mark.parametrize(
    ("stub", "expected_status", "expected_code"),
    (
        (
            FailingTextureCompressorStub(),
            500,
            "compression_failed",
        ),
        (
            TimeoutTextureCompressorStub(),
            504,
            "compression_timeout",
        ),
    ),
)
def test_compress_endpoint_maps_service_errors(
    stub: Any, expected_status: int, expected_code: str
) -> None:
    app.dependency_overrides[get_texture_compressor] = lambda: stub
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/textures/compress",
                files={
                    "file": (
                        "normal.png",
                        _png_bytes(),
                        "image/png",
                    )
                },
                data={"map_type": "normal"},
            )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == expected_status
    assert response.json()["detail"]["code"] == expected_code
