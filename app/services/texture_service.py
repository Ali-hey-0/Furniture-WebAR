"""Asynchronous KTX2/UASTC texture compression with an offline fallback."""

import asyncio
import io
import logging
import os
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional, Tuple

from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings


LOGGER = logging.getLogger(__name__)

KTX2_IDENTIFIER = b"\xABKTX 20\xBB\r\n\x1A\n"
KTX2_HEADER_SIZE = 80
KTX2_LEVEL_INDEX_ENTRY_SIZE = 24
SUPPORTED_MAP_TYPES = frozenset(("albedo", "normal", "orm"))
FALLBACK_MAX_DIMENSION = 1024
FALLBACK_MARKER = b"FurnitureWebAR offline PNG fallback"


class TextureCompressionError(RuntimeError):
    """Raised when no encoder can produce a usable KTX2 texture."""


class TextureCompressionTimeoutError(TextureCompressionError):
    """Raised when a texture encoder exceeds its execution deadline."""


class _EncoderUnavailableError(TextureCompressionError):
    """Internal signal used to continue to the next configured encoder."""


def validate_ktx2(
    ktx2_bytes: bytes, maximum_bytes: Optional[int] = None
) -> None:
    """Validate the KTX2 identifier, header, and level index bounds."""

    if not isinstance(ktx2_bytes, bytes):
        raise TypeError("ktx2_bytes must be bytes")
    if maximum_bytes is not None and len(ktx2_bytes) > maximum_bytes:
        raise ValueError(
            "KTX2 output exceeds maximum size of {0} bytes".format(
                maximum_bytes
            )
        )
    minimum_size = KTX2_HEADER_SIZE + KTX2_LEVEL_INDEX_ENTRY_SIZE
    if len(ktx2_bytes) < minimum_size:
        raise ValueError("KTX2 output is truncated")
    if not ktx2_bytes.startswith(KTX2_IDENTIFIER):
        raise ValueError("KTX2 output has an invalid identifier")

    header = struct.unpack_from("<13I2Q", ktx2_bytes, len(KTX2_IDENTIFIER))
    pixel_width = header[2]
    pixel_height = header[3]
    face_count = header[6]
    level_count = header[7]
    if pixel_width <= 0 or pixel_height <= 0:
        raise ValueError("KTX2 texture dimensions must be positive")
    if face_count not in (1, 6):
        raise ValueError("KTX2 face count must be 1 or 6")

    effective_level_count = max(1, level_count)
    level_index_end = (
        KTX2_HEADER_SIZE
        + effective_level_count * KTX2_LEVEL_INDEX_ENTRY_SIZE
    )
    if level_index_end > len(ktx2_bytes):
        raise ValueError("KTX2 level index is truncated")

    for level_index in range(effective_level_count):
        entry_offset = (
            KTX2_HEADER_SIZE
            + level_index * KTX2_LEVEL_INDEX_ENTRY_SIZE
        )
        byte_offset, byte_length, uncompressed_length = struct.unpack_from(
            "<3Q", ktx2_bytes, entry_offset
        )
        if byte_length <= 0 or uncompressed_length <= 0:
            raise ValueError("KTX2 image level must not be empty")
        if byte_offset < level_index_end:
            raise ValueError("KTX2 image level overlaps its header")
        if byte_offset + byte_length > len(ktx2_bytes):
            raise ValueError("KTX2 image level exceeds file bounds")


def _encode_key_value(key: str, value: str) -> bytes:
    key_and_value = (
        key.encode("utf-8")
        + b"\x00"
        + value.encode("utf-8")
        + b"\x00"
    )
    padding_length = (-len(key_and_value)) % 4
    return (
        struct.pack("<I", len(key_and_value))
        + key_and_value
        + b"\x00" * padding_length
    )


def build_fallback_ktx2(
    png_bytes: bytes,
    width: int,
    height: int,
    map_type: str,
) -> bytes:
    """Wrap optimized PNG data in a deterministic mock KTX2 container.

    This fallback is intentionally marked in KTX key/value metadata. It keeps
    offline tests and storage pipelines moving, but it is not a replacement
    for GPU-ready UASTC output from ``toktx`` or ``basisu``.
    """

    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("fallback payload must be a PNG image")
    if width <= 0 or height <= 0:
        raise ValueError("fallback dimensions must be positive")
    if map_type not in SUPPORTED_MAP_TYPES:
        raise ValueError("unsupported map_type: {0}".format(map_type))

    key_value_data = b"".join(
        (
            _encode_key_value(
                "KTXwriter", FALLBACK_MARKER.decode("ascii")
            ),
            _encode_key_value("webarFallbackFormat", "image/png"),
            _encode_key_value("webarMapType", map_type),
        )
    )
    level_index_offset = KTX2_HEADER_SIZE
    key_value_offset = (
        level_index_offset + KTX2_LEVEL_INDEX_ENTRY_SIZE
    )
    payload_offset = key_value_offset + len(key_value_data)
    payload_padding = (-payload_offset) % 8
    payload_offset += payload_padding

    # vkFormat=0 and a missing DFD deliberately identify this as a mock
    # container instead of misrepresenting PNG bytes as a GPU pixel format.
    header = struct.pack(
        "<13I2Q",
        0,  # vkFormat: VK_FORMAT_UNDEFINED
        1,  # typeSize
        width,
        height,
        0,  # pixelDepth
        0,  # layerCount
        1,  # faceCount
        1,  # levelCount
        0,  # supercompressionScheme
        0,  # dfdByteOffset
        0,  # dfdByteLength
        key_value_offset,
        len(key_value_data),
        0,  # sgdByteOffset
        0,  # sgdByteLength
    )
    level_index = struct.pack(
        "<3Q",
        payload_offset,
        len(png_bytes),
        len(png_bytes),
    )
    result = (
        KTX2_IDENTIFIER
        + header
        + level_index
        + key_value_data
        + b"\x00" * payload_padding
        + png_bytes
    )
    validate_ktx2(result)
    return result


def is_fallback_ktx2(ktx2_bytes: bytes) -> bool:
    """Return whether a KTX2 response is the marked offline PNG fallback."""

    return (
        isinstance(ktx2_bytes, bytes)
        and ktx2_bytes.startswith(KTX2_IDENTIFIER)
        and FALLBACK_MARKER in ktx2_bytes[:1024]
    )


def extract_fallback_png(ktx2_bytes: bytes) -> bytes:
    """Extract the PNG payload from a marked offline KTX2 container."""

    if not is_fallback_ktx2(ktx2_bytes):
        raise ValueError("texture is not a marked KTX2 PNG fallback")
    validate_ktx2(ktx2_bytes)
    payload_offset, payload_length, _ = struct.unpack_from(
        "<3Q", ktx2_bytes, KTX2_HEADER_SIZE
    )
    payload_end = payload_offset + payload_length
    png_bytes = ktx2_bytes[payload_offset:payload_end]
    if (
        len(png_bytes) != payload_length
        or not png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    ):
        raise ValueError("marked KTX2 fallback has an invalid PNG payload")
    return png_bytes


class KTX2CompressionService:
    """Compress PBR maps with ``toktx`` or ``basisu`` without blocking asyncio."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        toktx_path: Optional[str] = None,
        basisu_path: Optional[str] = None,
        process_timeout_seconds: Optional[float] = None,
        fallback_to_png: Optional[bool] = None,
    ) -> None:
        self.settings = settings or Settings()
        self.toktx_path = self._validated_executable(
            toktx_path
            if toktx_path is not None
            else self.settings.TOKTX_PATH,
            "toktx_path",
        )
        self.basisu_path = self._validated_executable(
            basisu_path
            if basisu_path is not None
            else self.settings.BASISU_PATH,
            "basisu_path",
        )
        timeout = (
            float(process_timeout_seconds)
            if process_timeout_seconds is not None
            else self.settings.KTX2_PROCESS_TIMEOUT_SECONDS
        )
        if timeout <= 0.0:
            raise ValueError("process_timeout_seconds must be positive")
        self.process_timeout_seconds = timeout
        self.fallback_to_png = (
            bool(fallback_to_png)
            if fallback_to_png is not None
            else self.settings.KTX2_FALLBACK_TO_PNG
        )

    @staticmethod
    def _validated_executable(value: str, field_name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("{0} must be a non-empty string".format(field_name))
        return value.strip()

    @staticmethod
    def _normalize_map_type(map_type: str) -> str:
        if not isinstance(map_type, str):
            raise TypeError("map_type must be a string")
        normalized = map_type.strip().lower()
        if normalized not in SUPPORTED_MAP_TYPES:
            raise ValueError(
                "map_type must be one of: {0}".format(
                    ", ".join(sorted(SUPPORTED_MAP_TYPES))
                )
            )
        return normalized

    def build_toktx_command(
        self,
        input_path: Path,
        output_path: Path,
        map_type: str,
    ) -> Tuple[str, ...]:
        """Build a legacy Khronos ``toktx`` UASTC command."""

        normalized_type = self._normalize_map_type(map_type)
        quality = "4" if normalized_type in ("normal", "orm") else "3"
        transfer_function = (
            "srgb" if normalized_type == "albedo" else "linear"
        )
        arguments = [
            self.toktx_path,
            "--t2",
            "--encode",
            "uastc",
            "--uastc_quality",
            quality,
            "--zcmp",
            "9",
            "--genmipmap",
            "--assign_oetf",
            transfer_function,
            "--assign_primaries",
            "bt709",
        ]  # type: List[str]
        if normalized_type == "normal":
            arguments.append("--normalize")
        arguments.extend((str(output_path), str(input_path)))
        return tuple(arguments)

    def build_basisu_command(
        self,
        input_path: Path,
        output_path: Path,
        map_type: str,
    ) -> Tuple[str, ...]:
        """Build a Basis Universal UASTC KTX2 command."""

        normalized_type = self._normalize_map_type(map_type)
        quality = "4" if normalized_type in ("normal", "orm") else "3"
        arguments = [
            self.basisu_path,
            "-ktx2",
            "-uastc",
            "-uastc_level",
            quality,
            "-mipmap",
        ]  # type: List[str]
        if normalized_type in ("normal", "orm"):
            arguments.append("-linear")
        arguments.extend(("-output_file", str(output_path), str(input_path)))
        return tuple(arguments)

    def _normalize_source_image(
        self, image_bytes: bytes
    ) -> Tuple[bytes, int, int]:
        if not isinstance(image_bytes, bytes):
            raise TypeError("image_bytes must be bytes")
        if not image_bytes:
            raise ValueError("image_bytes must not be empty")
        if len(image_bytes) > self.settings.MAX_UPLOAD_BYTES:
            raise ValueError(
                "image exceeds maximum input size of {0} bytes".format(
                    self.settings.MAX_UPLOAD_BYTES
                )
            )

        try:
            with Image.open(io.BytesIO(image_bytes)) as opened_image:
                width, height = opened_image.size
                if width <= 0 or height <= 0:
                    raise ValueError("image dimensions must be positive")
                if (
                    width * height
                    > self.settings.KTX2_MAX_SOURCE_PIXELS
                ):
                    raise ValueError(
                        "image exceeds maximum decoded pixel count of {0}".format(
                            self.settings.KTX2_MAX_SOURCE_PIXELS
                        )
                    )
                opened_image.load()
                oriented_image = ImageOps.exif_transpose(opened_image)
                # PBR maps are encoded as RGB. Converting explicitly strips
                # JFIF/Exif metadata and uncommon Pillow source modes.
                normalized_image = oriented_image.convert("RGB")
        except (
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            UnidentifiedImageError,
            OSError,
            SyntaxError,
            ValueError,
        ) as exc:
            raise ValueError(
                "image_bytes must contain a valid PNG, JPEG, or WebP image"
            ) from exc

        maximum_dimension = self.settings.MAX_TEXTURE_SIZE
        if max(normalized_image.size) > maximum_dimension:
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            normalized_image.thumbnail(
                (maximum_dimension, maximum_dimension),
                resample=resampling,
            )

        output = io.BytesIO()
        normalized_image.save(
            output,
            format="PNG",
            optimize=True,
            compress_level=9,
        )
        output_bytes = output.getvalue()
        output_width, output_height = normalized_image.size
        normalized_image.close()
        return output_bytes, output_width, output_height

    @staticmethod
    def _decode_process_output(
        output: bytes, maximum_characters: int = 4000
    ) -> str:
        decoded = output.decode("utf-8", errors="replace").strip()
        if len(decoded) > maximum_characters:
            return decoded[-maximum_characters:]
        return decoded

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
                "Texture encoder did not terminate promptly after kill",
                extra={"event": "texture_encoder_kill_timeout"},
            )

    async def _run_encoder(
        self,
        encoder_name: str,
        arguments: Tuple[str, ...],
        output_path: Path,
    ) -> bytes:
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
            raise _EncoderUnavailableError(
                "{0} executable was not found".format(encoder_name)
            ) from exc
        except OSError as exc:
            raise _EncoderUnavailableError(
                "failed to launch {0}: {1}".format(
                    encoder_name, type(exc).__name__
                )
            ) from exc

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(),
                timeout=self.process_timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            await self._terminate_process(process)
            raise TextureCompressionTimeoutError(
                "{0} exceeded {1:.3f} seconds".format(
                    encoder_name, self.process_timeout_seconds
                )
            ) from exc
        except asyncio.CancelledError:
            await self._terminate_process(process)
            raise

        stdout_text = self._decode_process_output(stdout_bytes)
        stderr_text = self._decode_process_output(stderr_bytes)
        if process.returncode != 0:
            raise TextureCompressionError(
                "{0} exited with status {1}: {2}".format(
                    encoder_name,
                    process.returncode,
                    stderr_text or stdout_text or "no diagnostic output",
                )
            )
        if not output_path.is_file():
            raise TextureCompressionError(
                "{0} completed without creating a KTX2 output".format(
                    encoder_name
                )
            )

        try:
            output_bytes = output_path.read_bytes()
            validate_ktx2(
                output_bytes, self.settings.KTX2_MAX_OUTPUT_BYTES
            )
        except (OSError, TypeError, ValueError) as exc:
            raise TextureCompressionError(
                "{0} produced invalid KTX2 output: {1}".format(
                    encoder_name, exc
                )
            ) from exc
        return output_bytes

    def _create_fallback(
        self,
        normalized_png: bytes,
        width: int,
        height: int,
        map_type: str,
    ) -> bytes:
        with Image.open(io.BytesIO(normalized_png)) as source_image:
            fallback_image = source_image.copy()
        if fallback_image.size != (width, height):
            fallback_image.close()
            raise TextureCompressionError(
                "normalized fallback dimensions are inconsistent"
            )

        if max(fallback_image.size) > FALLBACK_MAX_DIMENSION:
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            fallback_image.thumbnail(
                (FALLBACK_MAX_DIMENSION, FALLBACK_MAX_DIMENSION),
                resample=resampling,
            )

        while True:
            buffer = io.BytesIO()
            fallback_image.save(
                buffer,
                format="PNG",
                optimize=True,
                compress_level=9,
            )
            fallback_png = buffer.getvalue()
            fallback_width, fallback_height = fallback_image.size
            fallback_ktx2 = build_fallback_ktx2(
                fallback_png,
                fallback_width,
                fallback_height,
                map_type,
            )
            if (
                len(fallback_ktx2)
                <= self.settings.KTX2_MAX_OUTPUT_BYTES
            ):
                fallback_image.close()
                return fallback_ktx2
            if min(fallback_image.size) <= 64:
                fallback_image.close()
                raise TextureCompressionError(
                    "fallback texture cannot satisfy the configured output limit"
                )
            next_size = (
                max(1, int(fallback_image.width * 0.75)),
                max(1, int(fallback_image.height * 0.75)),
            )
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            resized_image = fallback_image.resize(
                next_size, resample=resampling
            )
            fallback_image.close()
            fallback_image = resized_image

    async def compress_pbr_map(
        self, image_bytes: bytes, map_type: str = "albedo"
    ) -> bytes:
        """Return UASTC KTX2 bytes, or a marked mock container when offline."""

        normalized_type = self._normalize_map_type(map_type)
        normalized_png, width, height = self._normalize_source_image(
            image_bytes
        )
        failures = []  # type: List[str]

        with tempfile.TemporaryDirectory(prefix="webar-ktx2-") as temp_dir:
            temporary_path = Path(temp_dir)
            input_path = temporary_path / "source.png"
            input_path.write_bytes(normalized_png)

            encoders = (
                ("toktx", self.build_toktx_command),
                ("basisu", self.build_basisu_command),
            )
            for encoder_name, command_builder in encoders:
                output_path = temporary_path / (
                    "{0}-{1}.ktx2".format(normalized_type, encoder_name)
                )
                arguments = command_builder(
                    input_path, output_path, normalized_type
                )
                try:
                    output_bytes = await self._run_encoder(
                        encoder_name, arguments, output_path
                    )
                except TextureCompressionTimeoutError:
                    raise
                except TextureCompressionError as exc:
                    failures.append(
                        "{0}: {1}".format(encoder_name, str(exc))
                    )
                    LOGGER.warning(
                        "KTX2 encoder attempt failed",
                        extra={
                            "event": "ktx2_encoder_attempt_failed",
                            "encoder": encoder_name,
                            "map_type": normalized_type,
                            "error_message": str(exc),
                        },
                    )
                    continue

                LOGGER.info(
                    "PBR texture compressed to KTX2",
                    extra={
                        "event": "ktx2_compression_completed",
                        "encoder": encoder_name,
                        "map_type": normalized_type,
                        "input_bytes": len(image_bytes),
                        "output_bytes": len(output_bytes),
                        "width": width,
                        "height": height,
                    },
                )
                return output_bytes

        if not self.fallback_to_png:
            raise TextureCompressionError(
                "all KTX2 encoders failed and fallback is disabled: {0}".format(
                    "; ".join(failures)
                )
            )

        fallback_bytes = self._create_fallback(
            normalized_png, width, height, normalized_type
        )
        LOGGER.warning(
            "Returning marked KTX2 PNG fallback",
            extra={
                "event": "ktx2_png_fallback_created",
                "map_type": normalized_type,
                "input_bytes": len(image_bytes),
                "output_bytes": len(fallback_bytes),
                "encoder_failures": failures,
            },
        )
        return fallback_bytes


__all__ = [
    "FALLBACK_MARKER",
    "KTX2CompressionService",
    "KTX2_IDENTIFIER",
    "SUPPORTED_MAP_TYPES",
    "TextureCompressionError",
    "TextureCompressionTimeoutError",
    "build_fallback_ktx2",
    "extract_fallback_png",
    "is_fallback_ktx2",
    "validate_ktx2",
]
