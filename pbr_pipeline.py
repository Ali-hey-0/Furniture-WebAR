"""Production-oriented extraction of web-ready PBR texture maps.

The pipeline returns RGB NumPy arrays. It constrains source texture resolution
and packs ORM channels, while final KTX2/BasisU encoding and the complete GLB
payload budget remain responsibilities of the downstream asset baking stage.
"""

import copy
import io
import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple, Union

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError


LOGGER = logging.getLogger(__name__)

ImageInput = Union[
    str,
    os.PathLike,
    np.ndarray,
    bytes,
    bytearray,
]


@dataclass(frozen=True)
class PBRMaterialResult:
    """Immutable container for extracted PBR maps and processing metadata."""

    albedo_map: np.ndarray
    normal_map: np.ndarray
    orm_map: np.ndarray
    metadata: Dict[str, object]

    def __post_init__(self) -> None:
        albedo = np.array(self.albedo_map, dtype=np.uint8, copy=True)
        normal = np.array(self.normal_map, dtype=np.uint8, copy=True)
        orm = np.array(self.orm_map, dtype=np.uint8, copy=True)
        for texture_map in (albedo, normal, orm):
            texture_map.setflags(write=False)
        object.__setattr__(self, "albedo_map", albedo)
        object.__setattr__(self, "normal_map", normal)
        object.__setattr__(self, "orm_map", orm)
        object.__setattr__(self, "metadata", copy.deepcopy(dict(self.metadata)))


class PBRTextureExtractor:
    """Convert a 2D material sample into albedo, normal, and packed ORM maps.

    Public color images are represented in RGB order. Encoded bytes and paths
    are normalized through Pillow first, with OpenCV as a decoding fallback.
    """

    ABSOLUTE_MAX_TEXTURE_SIZE = 2048
    LEGS_MAX_TEXTURE_SIZE = 1024
    PAYLOAD_BUDGET_BYTES = 5_000_000
    MAX_SOURCE_PIXELS = 64 * 1024 * 1024
    DEFAULT_ONNX_INPUT_SIZE = 518
    NORMAL_STRENGTH = 2.0
    ALLOWED_TARGET_ZONES = ("body", "cushion", "legs")

    # Base roughness, detail variation, and metallic value.
    MATERIAL_PROFILES = {
        "fabric": (210.0, 30.0, 0),
        "leather": (145.0, 35.0, 0),
        "wood": (170.0, 25.0, 0),
        "metal": (85.0, 30.0, 255),
        "plastic": (125.0, 20.0, 0),
        "generic": (165.0, 25.0, 0),
    }

    def __init__(
        self,
        max_texture_size: int = 2048,
        onnx_model_path: Optional[str] = None,
    ) -> None:
        if isinstance(max_texture_size, bool) or not isinstance(
            max_texture_size, (int, np.integer)
        ):
            raise ValueError("max_texture_size must be an integer")
        if max_texture_size <= 0:
            raise ValueError("max_texture_size must be positive")
        if max_texture_size > self.ABSOLUTE_MAX_TEXTURE_SIZE:
            raise ValueError(
                "max_texture_size cannot exceed {0}".format(
                    self.ABSOLUTE_MAX_TEXTURE_SIZE
                )
            )

        self.max_texture_size = int(max_texture_size)
        self.onnx_model_path = (
            str(Path(onnx_model_path).expanduser())
            if onnx_model_path is not None
            else None
        )
        self._onnx_session = None  # type: Optional[Any]
        self._onnx_input_name = None  # type: Optional[str]
        self._onnx_input_shape = None  # type: Optional[Tuple[int, int]]
        self._configure_optional_onnx_session()

    @staticmethod
    def _validate_image_array(image: np.ndarray, name: str = "image") -> np.ndarray:
        if not isinstance(image, np.ndarray):
            raise TypeError("{0} must be a NumPy array".format(name))
        if image.size == 0:
            raise ValueError("{0} must not be empty".format(name))
        if image.ndim not in (2, 3):
            raise ValueError(
                "{0} must be a 2D grayscale or 3D color array".format(name)
            )
        if image.ndim == 3 and image.shape[2] not in (1, 3, 4):
            raise ValueError(
                "{0} must have 1, 3, or 4 channels".format(name)
            )
        if not np.issubdtype(image.dtype, np.number) or image.dtype == np.bool_:
            raise ValueError("{0} must have a numeric non-boolean dtype".format(name))
        if np.issubdtype(image.dtype, np.floating) and not np.all(
            np.isfinite(image)
        ):
            raise ValueError("{0} contains NaN or infinite values".format(name))
        return np.ascontiguousarray(image)

    @classmethod
    def _to_uint8(cls, image: np.ndarray, name: str = "image") -> np.ndarray:
        validated = cls._validate_image_array(image, name)
        if validated.dtype == np.uint8:
            return np.array(validated, copy=True)

        minimum = float(np.min(validated))
        maximum = float(np.max(validated))
        if minimum < 0.0:
            raise ValueError("{0} values must not be negative".format(name))

        if np.issubdtype(validated.dtype, np.floating):
            if maximum <= 1.0:
                converted = validated.astype(np.float32) * 255.0
            elif maximum <= 255.0:
                converted = validated.astype(np.float32)
            else:
                raise ValueError(
                    "{0} floating-point values must be in [0, 1] or [0, 255]".format(
                        name
                    )
                )
        elif maximum <= 255.0:
            converted = validated.astype(np.float32)
        elif np.issubdtype(validated.dtype, np.unsignedinteger):
            dtype_maximum = float(np.iinfo(validated.dtype).max)
            converted = validated.astype(np.float32) * (255.0 / dtype_maximum)
        else:
            raise ValueError(
                "{0} integer values must be in [0, 255]".format(name)
            )
        return np.clip(np.rint(converted), 0.0, 255.0).astype(np.uint8)

    @classmethod
    def _to_rgb_uint8(cls, image: np.ndarray) -> np.ndarray:
        converted = cls._to_uint8(image)
        if converted.ndim == 2:
            return cv2.cvtColor(converted, cv2.COLOR_GRAY2RGB)
        if converted.shape[2] == 1:
            return cv2.cvtColor(converted[:, :, 0], cv2.COLOR_GRAY2RGB)
        if converted.shape[2] == 3:
            return converted
        return cv2.cvtColor(converted, cv2.COLOR_RGBA2RGB)

    @classmethod
    def _decode_encoded_image(
        cls, encoded_bytes: bytes, source_name: str
    ) -> np.ndarray:
        if not encoded_bytes:
            raise ValueError("{0} must not be empty".format(source_name))

        pillow_error = None  # type: Optional[Exception]
        try:
            with Image.open(io.BytesIO(encoded_bytes)) as opened_image:
                width, height = opened_image.size
                if (
                    width <= 0
                    or height <= 0
                    or width * height > cls.MAX_SOURCE_PIXELS
                ):
                    raise Image.DecompressionBombError(
                        "{0} has invalid or excessive dimensions".format(
                            source_name
                        )
                    )
                opened_image.load()
                oriented_image = ImageOps.exif_transpose(opened_image)
                rgb_image = oriented_image.convert("RGB")
                decoded_rgb = np.asarray(
                    rgb_image, dtype=np.uint8
                ).copy()
                rgb_image.close()
                return cls._validate_image_array(
                    decoded_rgb, source_name
                )
        except (
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ) as exc:
            raise ValueError(
                "{0} exceeds the decoded image safety limit".format(
                    source_name
                )
            ) from exc
        except (
            UnidentifiedImageError,
            OSError,
            SyntaxError,
            ValueError,
        ) as exc:
            pillow_error = exc

        try:
            encoded_array = np.frombuffer(
                encoded_bytes, dtype=np.uint8
            )
            decoded = cv2.imdecode(
                encoded_array, cv2.IMREAD_UNCHANGED
            )
        except (cv2.error, ValueError) as exc:
            raise ValueError(
                "{0} is not a decodable JPEG, JFIF, PNG, or WebP image".format(
                    source_name
                )
            ) from exc
        if decoded is None or decoded.size == 0:
            raise ValueError(
                "{0} is not a decodable JPEG, JFIF, PNG, or WebP image".format(
                    source_name
                )
            ) from pillow_error

        decoded_uint8 = cls._to_uint8(
            cls._validate_image_array(decoded, source_name),
            source_name,
        )
        if decoded_uint8.ndim == 2:
            return cv2.cvtColor(decoded_uint8, cv2.COLOR_GRAY2RGB)
        if decoded_uint8.shape[2] == 1:
            return cv2.cvtColor(
                decoded_uint8[:, :, 0], cv2.COLOR_GRAY2RGB
            )
        if decoded_uint8.shape[2] == 3:
            return cv2.cvtColor(decoded_uint8, cv2.COLOR_BGR2RGB)
        return cv2.cvtColor(decoded_uint8, cv2.COLOR_BGRA2RGB)

    @classmethod
    def _load_rgb_image(cls, image_path_or_array: ImageInput) -> np.ndarray:
        if isinstance(image_path_or_array, np.ndarray):
            return cls._to_rgb_uint8(image_path_or_array)
        if isinstance(image_path_or_array, (bytes, bytearray)):
            return cls._decode_encoded_image(
                bytes(image_path_or_array), "image bytes"
            )
        if not isinstance(image_path_or_array, (str, os.PathLike)):
            raise TypeError(
                "image_path_or_array must be encoded bytes, a path, "
                "or a NumPy array"
            )

        image_path = Path(image_path_or_array).expanduser()
        if not image_path.is_file():
            raise FileNotFoundError(
                "image path does not exist or is not a file: {0}".format(image_path)
            )
        try:
            encoded_bytes = image_path.read_bytes()
        except OSError as exc:
            raise ValueError(
                "failed to read image file: {0}".format(image_path)
            ) from exc
        return cls._decode_encoded_image(
            encoded_bytes, "image file {0}".format(image_path)
        )

    def _configure_optional_onnx_session(self) -> None:
        if self.onnx_model_path is None:
            return

        model_path = Path(self.onnx_model_path)
        if not model_path.is_file():
            LOGGER.warning(
                "Depth model is unavailable; gradient normal fallback enabled",
                extra={
                    "event": "onnx_model_missing",
                    "model_path": str(model_path),
                },
            )
            return

        try:
            import onnxruntime as ort

            available_providers = ort.get_available_providers()
            provider_preference = [
                provider
                for provider in (
                    "CUDAExecutionProvider",
                    "DmlExecutionProvider",
                    "CPUExecutionProvider",
                )
                if provider in available_providers
            ]
            if not provider_preference:
                raise RuntimeError("ONNX Runtime has no compatible execution provider")

            session_options = ort.SessionOptions()
            session_options.log_severity_level = 3
            session = ort.InferenceSession(
                str(model_path),
                sess_options=session_options,
                providers=provider_preference,
            )
            model_inputs = session.get_inputs()
            if not model_inputs:
                raise ValueError("ONNX model exposes no inputs")
            input_metadata = model_inputs[0]
            input_shape = input_metadata.shape
            input_height = self.DEFAULT_ONNX_INPUT_SIZE
            input_width = self.DEFAULT_ONNX_INPUT_SIZE
            if len(input_shape) >= 4:
                if isinstance(input_shape[-2], (int, np.integer)):
                    input_height = int(input_shape[-2])
                if isinstance(input_shape[-1], (int, np.integer)):
                    input_width = int(input_shape[-1])
            if input_height <= 0 or input_width <= 0:
                raise ValueError("ONNX model has invalid input dimensions")

            self._onnx_session = session
            self._onnx_input_name = str(input_metadata.name)
            self._onnx_input_shape = (input_height, input_width)
            LOGGER.info(
                "Depth-Anything ONNX model loaded",
                extra={
                    "event": "onnx_model_loaded",
                    "model_path": str(model_path),
                    "input_height": input_height,
                    "input_width": input_width,
                    "providers": provider_preference,
                },
            )
        except Exception as exc:
            self._onnx_session = None
            self._onnx_input_name = None
            self._onnx_input_shape = None
            LOGGER.warning(
                "Depth model initialization failed; gradient fallback enabled",
                extra={
                    "event": "onnx_initialization_failed",
                    "model_path": str(model_path),
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )

    @staticmethod
    def _restore_dtype(image: np.ndarray, dtype: np.dtype) -> np.ndarray:
        if np.issubdtype(dtype, np.integer):
            limits = np.iinfo(dtype)
            return np.clip(np.rint(image), limits.min, limits.max).astype(dtype)
        return image.astype(dtype)

    def make_seamless_tiling(
        self, image: np.ndarray, overlap_ratio: float = 0.15
    ) -> np.ndarray:
        """Feather opposing edges while preserving the input resolution and dtype.

        The full 2K/1K output size is established by ``process_material`` before
        this operation. Opposing outermost rows and columns are made identical,
        providing continuous sampling when the texture uses repeat wrapping.
        """

        validated = self._validate_image_array(image)
        try:
            numeric_overlap = float(overlap_ratio)
        except (TypeError, ValueError) as exc:
            raise ValueError("overlap_ratio must be a finite number") from exc
        if (
            not math.isfinite(numeric_overlap)
            or numeric_overlap <= 0.0
            or numeric_overlap >= 0.5
        ):
            raise ValueError("overlap_ratio must be greater than 0 and less than 0.5")

        height, width = validated.shape[:2]
        smaller_dimension = min(height, width)
        if smaller_dimension <= 1:
            return np.array(validated, copy=True)
        overlap_pixels = max(1, int(round(smaller_dimension * numeric_overlap)))
        overlap_pixels = min(overlap_pixels, max(1, (smaller_dimension - 1) // 2))

        working = validated.astype(np.float32, copy=True)
        for offset in range(overlap_pixels):
            feather = float(offset) / float(overlap_pixels)
            left = np.array(working[:, offset], copy=True)
            right = np.array(working[:, width - 1 - offset], copy=True)
            shared = (left + right) * 0.5
            working[:, offset] = shared * (1.0 - feather) + left * feather
            working[:, width - 1 - offset] = (
                shared * (1.0 - feather) + right * feather
            )

        for offset in range(overlap_pixels):
            feather = float(offset) / float(overlap_pixels)
            top = np.array(working[offset, :], copy=True)
            bottom = np.array(working[height - 1 - offset, :], copy=True)
            shared = (top + bottom) * 0.5
            working[offset, :] = shared * (1.0 - feather) + top * feather
            working[height - 1 - offset, :] = (
                shared * (1.0 - feather) + bottom * feather
            )

        return self._restore_dtype(working, validated.dtype)

    def extract_albedo_delight(self, image: np.ndarray) -> np.ndarray:
        """Flatten low-frequency illumination in LAB while retaining texture detail."""

        rgb_image = self._to_rgb_uint8(image)
        lab_image = cv2.cvtColor(rgb_image, cv2.COLOR_RGB2LAB).astype(np.float32)
        luminance = lab_image[:, :, 0]
        sigma = max(2.0, float(min(luminance.shape)) / 24.0)
        illumination = cv2.GaussianBlur(
            luminance,
            (0, 0),
            sigmaX=sigma,
            sigmaY=sigma,
            borderType=cv2.BORDER_REFLECT_101,
        )
        reference_luminance = float(np.median(illumination))
        corrected_luminance = (
            (luminance + 1.0)
            / (illumination + 1.0)
            * (reference_luminance + 1.0)
            - 1.0
        )
        # A small source contribution prevents over-flattening fine weave/pore detail.
        corrected_luminance = (
            corrected_luminance * 0.85 + luminance * 0.15
        )
        lab_image[:, :, 0] = np.clip(corrected_luminance, 0.0, 255.0)
        corrected_lab = np.rint(lab_image).astype(np.uint8)
        albedo = cv2.cvtColor(corrected_lab, cv2.COLOR_LAB2RGB)

        LOGGER.info(
            "Albedo illumination normalization completed",
            extra={
                "event": "albedo_delighted",
                "width": int(albedo.shape[1]),
                "height": int(albedo.shape[0]),
                "illumination_sigma": sigma,
            },
        )
        return albedo

    @staticmethod
    def _normalize_height_map(height_map: np.ndarray) -> np.ndarray:
        height = np.asarray(height_map, dtype=np.float32)
        if height.ndim != 2 or height.size == 0:
            raise ValueError("height map must be a non-empty 2D array")
        if not np.all(np.isfinite(height)):
            raise ValueError("height map contains NaN or infinite values")
        low, high = np.percentile(height, (2.0, 98.0))
        dynamic_range = float(high - low)
        if dynamic_range <= 1.0e-8:
            return np.zeros(height.shape, dtype=np.float32)
        return np.clip((height - float(low)) / dynamic_range, 0.0, 1.0)

    def _infer_height_map_onnx(self, rgb_image: np.ndarray) -> np.ndarray:
        if (
            self._onnx_session is None
            or self._onnx_input_name is None
            or self._onnx_input_shape is None
        ):
            raise RuntimeError("ONNX depth session is not available")

        input_height, input_width = self._onnx_input_shape
        resized = cv2.resize(
            rgb_image,
            (input_width, input_height),
            interpolation=cv2.INTER_CUBIC,
        )
        tensor = resized.astype(np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        standard_deviation = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        tensor = (tensor - mean) / standard_deviation
        tensor = np.transpose(tensor, (2, 0, 1))[np.newaxis, ...]

        outputs = self._onnx_session.run(
            None, {self._onnx_input_name: np.ascontiguousarray(tensor)}
        )
        if not outputs:
            raise ValueError("ONNX model returned no output")
        depth = np.asarray(outputs[0], dtype=np.float32)
        depth = np.squeeze(depth)
        if depth.ndim == 3:
            if depth.shape[0] == 1:
                depth = depth[0]
            elif depth.shape[-1] == 1:
                depth = depth[:, :, 0]
        if depth.ndim != 2:
            raise ValueError(
                "unsupported ONNX depth output shape: {0}".format(depth.shape)
            )
        depth = cv2.resize(
            depth,
            (rgb_image.shape[1], rgb_image.shape[0]),
            interpolation=cv2.INTER_CUBIC,
        )
        return self._normalize_height_map(depth)

    @staticmethod
    def _fallback_height_map(rgb_image: np.ndarray) -> np.ndarray:
        grayscale = cv2.cvtColor(rgb_image, cv2.COLOR_RGB2GRAY).astype(np.float32)
        grayscale /= 255.0
        local_average = cv2.GaussianBlur(
            grayscale,
            (0, 0),
            sigmaX=2.0,
            sigmaY=2.0,
            borderType=cv2.BORDER_REFLECT_101,
        )
        detail = grayscale - local_average
        height = np.clip(grayscale * 0.70 + detail * 0.30 + 0.15, 0.0, 1.0)
        return height.astype(np.float32)

    def _height_to_normal_map(self, height_map: np.ndarray) -> np.ndarray:
        height = self._normalize_height_map(height_map)
        padded = np.pad(height, ((1, 1), (1, 1)), mode="wrap")
        gradient_x = cv2.Scharr(
            padded, cv2.CV_32F, 1, 0, borderType=cv2.BORDER_CONSTANT
        )[1:-1, 1:-1]
        gradient_y = cv2.Scharr(
            padded, cv2.CV_32F, 0, 1, borderType=cv2.BORDER_CONSTANT
        )[1:-1, 1:-1]
        gradient_x /= 16.0
        gradient_y /= 16.0

        normal_x = -self.NORMAL_STRENGTH * gradient_x
        normal_y = -self.NORMAL_STRENGTH * gradient_y
        normalization = np.sqrt(
            normal_x * normal_x + normal_y * normal_y + 1.0
        )
        normal_x /= normalization
        normal_y /= normalization
        normal_z = 1.0 / normalization

        encoded = np.empty((height.shape[0], height.shape[1], 3), dtype=np.uint8)
        encoded[:, :, 0] = np.clip(
            np.rint((normal_x * 0.5 + 0.5) * 255.0), 0.0, 255.0
        ).astype(np.uint8)
        encoded[:, :, 1] = np.clip(
            np.rint((normal_y * 0.5 + 0.5) * 255.0), 0.0, 255.0
        ).astype(np.uint8)
        encoded[:, :, 2] = np.clip(
            np.rint((normal_z * 0.5 + 0.5) * 255.0), 128.0, 255.0
        ).astype(np.uint8)

        # Feathering encoded vectors makes normal boundaries tile exactly.
        seamless = self.make_seamless_tiling(encoded)
        vectors = seamless.astype(np.float32) / 127.5 - 1.0
        vector_lengths = np.linalg.norm(vectors, axis=2, keepdims=True)
        vector_lengths = np.maximum(vector_lengths, 1.0e-8)
        vectors /= vector_lengths
        vectors[:, :, 2] = np.abs(vectors[:, :, 2])
        vectors /= np.maximum(
            np.linalg.norm(vectors, axis=2, keepdims=True), 1.0e-8
        )
        renormalized = np.clip(
            np.rint((vectors * 0.5 + 0.5) * 255.0), 0.0, 255.0
        ).astype(np.uint8)
        return renormalized

    def _generate_normal_map_with_backend(
        self, albedo_image: np.ndarray
    ) -> Tuple[np.ndarray, str]:
        rgb_albedo = self._to_rgb_uint8(albedo_image)
        if self._onnx_session is not None:
            try:
                height_map = self._infer_height_map_onnx(rgb_albedo)
                normal_map = self._height_to_normal_map(height_map)
                LOGGER.info(
                    "Normal map generated with ONNX depth inference",
                    extra={
                        "event": "normal_map_generated",
                        "backend": "depth_anything_v2_onnx",
                        "width": int(normal_map.shape[1]),
                        "height": int(normal_map.shape[0]),
                    },
                )
                return normal_map, "depth_anything_v2_onnx"
            except Exception as exc:
                LOGGER.warning(
                    "ONNX inference failed; using gradient normal fallback",
                    extra={
                        "event": "onnx_inference_failed",
                        "error_type": type(exc).__name__,
                        "error_message": str(exc),
                    },
                )

        height_map = self._fallback_height_map(rgb_albedo)
        normal_map = self._height_to_normal_map(height_map)
        LOGGER.info(
            "Normal map generated with gradient fallback",
            extra={
                "event": "normal_map_generated",
                "backend": "scharr_fallback",
                "width": int(normal_map.shape[1]),
                "height": int(normal_map.shape[0]),
            },
        )
        return normal_map, "scharr_fallback"

    def generate_normal_map(self, albedo_image: np.ndarray) -> np.ndarray:
        """Generate an RGB tangent-space normal map with a positive Z component."""

        normal_map, _ = self._generate_normal_map_with_backend(albedo_image)
        return normal_map

    @classmethod
    def _coerce_single_channel_map(
        cls, texture_map: np.ndarray, name: str
    ) -> np.ndarray:
        validated = cls._validate_image_array(texture_map, name)
        if validated.ndim == 3:
            if validated.shape[2] != 1:
                raise ValueError("{0} must be a single-channel map".format(name))
            validated = validated[:, :, 0]
        return cls._to_uint8(validated, name)

    def pack_orm_texture(
        self,
        roughness: np.ndarray,
        metallic: np.ndarray,
        occlusion: Optional[np.ndarray] = None,
    ) -> np.ndarray:
        """Pack glTF ORM channels as R=AO, G=roughness, B=metallic."""

        roughness_channel = self._coerce_single_channel_map(
            roughness, "roughness"
        )
        metallic_channel = self._coerce_single_channel_map(metallic, "metallic")
        if roughness_channel.shape != metallic_channel.shape:
            raise ValueError(
                "roughness and metallic maps must have matching dimensions"
            )

        if occlusion is None:
            occlusion_channel = np.full(
                roughness_channel.shape, 255, dtype=np.uint8
            )
        else:
            occlusion_channel = self._coerce_single_channel_map(
                occlusion, "occlusion"
            )
            if occlusion_channel.shape != roughness_channel.shape:
                raise ValueError(
                    "occlusion, roughness, and metallic maps must have "
                    "matching dimensions"
                )

        orm = np.stack(
            (occlusion_channel, roughness_channel, metallic_channel), axis=2
        )
        LOGGER.info(
            "ORM channels packed",
            extra={
                "event": "orm_packed",
                "width": int(orm.shape[1]),
                "height": int(orm.shape[0]),
                "channel_r": "occlusion",
                "channel_g": "roughness",
                "channel_b": "metallic",
            },
        )
        return orm

    @staticmethod
    def _normalize_target_zone(target_zone: str) -> str:
        if not isinstance(target_zone, str) or not target_zone.strip():
            raise ValueError("target_zone must be a non-empty string")
        normalized = target_zone.strip().lower()
        if normalized.startswith("zone_"):
            normalized = normalized[5:]
        if normalized not in PBRTextureExtractor.ALLOWED_TARGET_ZONES:
            raise ValueError(
                "target_zone must be one of: {0}".format(
                    ", ".join(PBRTextureExtractor.ALLOWED_TARGET_ZONES)
                )
            )
        return normalized

    @classmethod
    def _normalize_material_category(cls, material_category: str) -> str:
        if not isinstance(material_category, str) or not material_category.strip():
            raise ValueError("material_category must be a non-empty string")
        normalized = material_category.strip().lower()
        aliases = {
            "textile": "fabric",
            "cloth": "fabric",
            "steel": "metal",
            "aluminum": "metal",
            "aluminium": "metal",
        }
        normalized = aliases.get(normalized, normalized)
        if normalized not in cls.MATERIAL_PROFILES:
            LOGGER.warning(
                "Unknown material category; using generic PBR profile",
                extra={
                    "event": "material_profile_fallback",
                    "requested_material_category": normalized,
                },
            )
            return "generic"
        return normalized

    def _target_resolution(self, normalized_zone: str) -> int:
        if normalized_zone == "legs":
            return min(self.max_texture_size, self.LEGS_MAX_TEXTURE_SIZE)
        return self.max_texture_size

    @staticmethod
    def _resize_square(rgb_image: np.ndarray, target_resolution: int) -> np.ndarray:
        height, width = rgb_image.shape[:2]
        crop_size = min(height, width)
        top = (height - crop_size) // 2
        left = (width - crop_size) // 2
        square = rgb_image[top : top + crop_size, left : left + crop_size]
        if square.shape[0] == target_resolution:
            return np.array(square, copy=True)
        interpolation = (
            cv2.INTER_AREA
            if crop_size > target_resolution
            else cv2.INTER_CUBIC
        )
        return cv2.resize(
            square,
            (target_resolution, target_resolution),
            interpolation=interpolation,
        )

    def _estimate_orm_channels(
        self, albedo_map: np.ndarray, material_category: str
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        base_roughness, detail_variation, metallic_value = self.MATERIAL_PROFILES[
            material_category
        ]
        grayscale = cv2.cvtColor(albedo_map, cv2.COLOR_RGB2GRAY).astype(np.float32)
        local_average = cv2.GaussianBlur(
            grayscale,
            (0, 0),
            sigmaX=3.0,
            sigmaY=3.0,
            borderType=cv2.BORDER_REFLECT_101,
        )
        local_detail = np.abs(grayscale - local_average)
        detail_reference = float(np.percentile(local_detail, 95.0))
        if detail_reference <= 1.0e-8:
            normalized_detail = np.zeros(grayscale.shape, dtype=np.float32)
        else:
            normalized_detail = np.clip(
                local_detail / detail_reference, 0.0, 1.0
            )
        roughness = np.clip(
            base_roughness + detail_variation * normalized_detail, 0.0, 255.0
        ).astype(np.uint8)

        crevices = np.maximum(local_average - grayscale, 0.0)
        crevice_reference = float(np.percentile(crevices, 95.0))
        if crevice_reference <= 1.0e-8:
            occlusion = np.full(grayscale.shape, 255, dtype=np.uint8)
        else:
            normalized_crevices = np.clip(
                crevices / crevice_reference, 0.0, 1.0
            )
            occlusion = np.clip(
                255.0 - normalized_crevices * 72.0, 0.0, 255.0
            ).astype(np.uint8)

        metallic = np.full(
            grayscale.shape, int(metallic_value), dtype=np.uint8
        )
        roughness = self.make_seamless_tiling(roughness)
        occlusion = self.make_seamless_tiling(occlusion)
        return roughness, metallic, occlusion

    def process_material(
        self,
        image_path_or_array: ImageInput,
        material_category: str = "fabric",
        target_zone: str = "body",
    ) -> PBRMaterialResult:
        """Run the complete material-map extraction pipeline."""

        normalized_zone = self._normalize_target_zone(target_zone)
        normalized_category = self._normalize_material_category(material_category)
        rgb_source = self._load_rgb_image(image_path_or_array)
        source_height, source_width = rgb_source.shape[:2]
        target_resolution = self._target_resolution(normalized_zone)
        prepared = self._resize_square(rgb_source, target_resolution)

        albedo = self.extract_albedo_delight(prepared)
        albedo = self.make_seamless_tiling(albedo)
        normal, normal_backend = self._generate_normal_map_with_backend(albedo)
        roughness, metallic, occlusion = self._estimate_orm_channels(
            albedo, normalized_category
        )
        orm = self.pack_orm_texture(roughness, metallic, occlusion)

        uncompressed_bytes = int(albedo.nbytes + normal.nbytes + orm.nbytes)
        metadata = {
            "resolution": {
                "width": target_resolution,
                "height": target_resolution,
            },
            "resolution_px": (target_resolution, target_resolution),
            "source_resolution": {
                "width": int(source_width),
                "height": int(source_height),
            },
            "channel_mapping": {
                "albedo": {"R": "red", "G": "green", "B": "blue"},
                "normal": {"R": "x", "G": "y", "B": "z"},
                "orm": {
                    "R": "occlusion",
                    "G": "roughness",
                    "B": "metallic",
                },
            },
            "material_category": normalized_category,
            "target_zone": normalized_zone,
            "normal_backend": normal_backend,
            "color_space": {
                "albedo": "sRGB",
                "normal": "linear",
                "orm": "linear",
            },
            "payload_budget": {
                "max_encoded_bytes": self.PAYLOAD_BUDGET_BYTES,
                "orm_packed": True,
                "requires_ktx2_basisu_compression": True,
            },
            "uncompressed_array_bytes": uncompressed_bytes,
        }

        LOGGER.info(
            "PBR material extraction completed",
            extra={
                "event": "pbr_material_processed",
                "material_category": normalized_category,
                "target_zone": normalized_zone,
                "resolution": target_resolution,
                "normal_backend": normal_backend,
                "uncompressed_array_bytes": uncompressed_bytes,
                "encoded_payload_budget_bytes": self.PAYLOAD_BUDGET_BYTES,
            },
        )
        return PBRMaterialResult(
            albedo_map=albedo,
            normal_map=normal,
            orm_map=orm,
            metadata=metadata,
        )


__all__ = ["PBRMaterialResult", "PBRTextureExtractor"]
