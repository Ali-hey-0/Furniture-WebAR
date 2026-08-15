"""Master image-to-configurator asset workflow."""

import asyncio
import io
import json
import logging
import struct
import time
import uuid
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import cv2
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings
from app.services.ar_export_service import ARExportService
from app.schemas.calibration import OperatorDimensions
from app.schemas.manifest import (
    ConfiguratorManifest,
    DimensionVarianceRatios,
    GeometryProvenance,
    MaterialConfig,
    PhysicalDimensions,
    ScaleQAMetadata,
)
from app.services.blender_service import BlenderPipelineService
from app.services.geometry_service import (
    FALLBACK_PROVIDER,
    GeometryGenerationError,
    GeometryGenerationResult,
    GeometryGenerator,
    apply_uniform_scale_to_glb,
    extract_glb_dimensions,
    validate_glb,
)
from app.services.fallback_geometry import build_fallback_sofa_glb
from app.services.geometry.scale_calibrator import ScaleCalibrator
from app.services.qa_validator import QAGateValidator, QAResult
from app.services.storage_service import StorageService
from app.services.texture_service import (
    KTX2CompressionService,
    build_fallback_ktx2,
    extract_fallback_png,
    is_fallback_ktx2,
)
from pbr_pipeline import PBRTextureExtractor
from calibrate_a4 import A4Calibrator


LOGGER = logging.getLogger(__name__)
PROCEDURAL_TEXTURE_SIZE = 128


class PipelineExecutionError(RuntimeError):
    """Raised when a non-QA pipeline stage cannot complete."""

    def __init__(
        self,
        stage: str,
        message: str,
        diagnostics: Optional[Sequence[str]] = None,
    ) -> None:
        RuntimeError.__init__(
            self, "{0} stage failed: {1}".format(stage, message)
        )
        self.stage = stage
        self.diagnostics = tuple(diagnostics or ())


class PipelineQAFailure(PipelineExecutionError):
    """Raised before publication when one or more QA gates fail."""

    def __init__(self, errors: List[str]) -> None:
        PipelineExecutionError.__init__(
            self, "qa", "; ".join(errors) or "quality gate rejected assets"
        )
        self.qa_errors = tuple(errors)


class PipelineOrchestrator:
    """Compose geometry, PBR, QA, and storage services into one workflow."""

    def __init__(
        self,
        geometry_generator: GeometryGenerator,
        blender_pipeline: BlenderPipelineService,
        texture_compressor: KTX2CompressionService,
        qa_validator: QAGateValidator,
        storage_service: StorageService,
        material_extractor: Optional[PBRTextureExtractor] = None,
        settings: Optional[Settings] = None,
        ar_export_service: Optional[ARExportService] = None,
    ) -> None:
        dependencies = (
            ("geometry_generator", geometry_generator),
            ("blender_pipeline", blender_pipeline),
            ("texture_compressor", texture_compressor),
            ("qa_validator", qa_validator),
            ("storage_service", storage_service),
        )
        for dependency_name, dependency in dependencies:
            if dependency is None:
                raise ValueError(
                    "{0} must not be None".format(dependency_name)
                )
        self.geometry_generator = geometry_generator
        self.blender_pipeline = blender_pipeline
        self.texture_compressor = texture_compressor
        self.qa_validator = qa_validator
        self.storage_service = storage_service
        self.ar_export_service = ar_export_service
        inherited_settings = getattr(geometry_generator, "settings", None)
        self.settings = (
            settings
            if settings is not None
            else inherited_settings
            if isinstance(inherited_settings, Settings)
            else Settings()
        )
        self.material_extractor = (
            material_extractor
            if material_extractor is not None
            else PBRTextureExtractor()
        )

    def _decode_source_image(self, image_bytes: bytes) -> np.ndarray:
        if not isinstance(image_bytes, bytes):
            raise TypeError("image_bytes must be bytes")
        if not image_bytes:
            raise ValueError("image_bytes must not be empty")
        try:
            with Image.open(io.BytesIO(image_bytes)) as opened_image:
                width, height = opened_image.size
                if (
                    width <= 0
                    or height <= 0
                    or width * height
                    > self.settings.KTX2_MAX_SOURCE_PIXELS
                ):
                    raise ValueError(
                        "image dimensions exceed the configured safety limit"
                    )
                opened_image.load()
                oriented = ImageOps.exif_transpose(opened_image)
                rgb_image = oriented.convert("RGB")
                result = np.asarray(rgb_image, dtype=np.uint8).copy()
                rgb_image.close()
        except (
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            UnidentifiedImageError,
            OSError,
        ) as exc:
            raise ValueError(
                "image_bytes must contain a valid PNG, JPEG, or WebP image"
            ) from exc
        return result

    @staticmethod
    def _array_to_png_bytes(texture_map: np.ndarray) -> bytes:
        if not isinstance(texture_map, np.ndarray):
            raise TypeError("PBR texture map must be a NumPy array")
        if texture_map.dtype != np.uint8:
            raise ValueError("PBR texture map must use uint8 channels")
        if (
            texture_map.ndim != 3
            or texture_map.shape[2] not in (3, 4)
            or texture_map.size == 0
        ):
            raise ValueError("PBR texture map must be non-empty RGB or RGBA")
        image = Image.fromarray(texture_map)
        output = io.BytesIO()
        image.save(
            output,
            format="PNG",
            optimize=True,
            compress_level=9,
        )
        image.close()
        return output.getvalue()

    def _extract_pbr_maps(
        self,
        image_bytes: bytes,
        material_category: str,
        target_zone: str = "body",
    ) -> Dict[str, bytes]:
        source_image = self._decode_source_image(image_bytes)
        material_result = self.material_extractor.process_material(
            source_image,
            material_category=material_category,
            target_zone=target_zone,
        )
        return {
            "albedo": self._array_to_png_bytes(
                material_result.albedo_map
            ),
            "normal": self._array_to_png_bytes(
                material_result.normal_map
            ),
            "orm": self._array_to_png_bytes(material_result.orm_map),
        }

    async def _compress_maps(
        self, pbr_maps: Dict[str, bytes]
    ) -> Dict[str, bytes]:
        map_types = ("albedo", "normal", "orm")
        compressed_values = await asyncio.gather(
            *(
                self.texture_compressor.compress_pbr_map(
                    pbr_maps[map_type], map_type=map_type
                )
                for map_type in map_types
            )
        )
        return dict(zip(map_types, compressed_values))

    @staticmethod
    def _resize_texture_png(image_bytes: bytes, maximum_dimension: int) -> bytes:
        """Resize one source PBR map without carrying source metadata.

        This is used only by the aggregate payload guard. The normal and ORM
        maps remain three-channel RGB images; resizing does not change their
        channel contract.
        """

        if maximum_dimension < 64:
            raise ValueError("maximum_dimension must be at least 64")
        with Image.open(io.BytesIO(image_bytes)) as source:
            source.load()
            image = ImageOps.exif_transpose(source).convert("RGB")
        try:
            if max(image.size) > maximum_dimension:
                resampling = getattr(Image, "Resampling", Image).LANCZOS
                image.thumbnail(
                    (maximum_dimension, maximum_dimension),
                    resample=resampling,
                )
            output = io.BytesIO()
            image.save(
                output,
                format="PNG",
                optimize=True,
                compress_level=9,
            )
            return output.getvalue()
        finally:
            image.close()

    @staticmethod
    def _delivery_zone_maps(
        compressed_zone_maps: Dict[str, Dict[str, bytes]]
    ) -> Dict[str, Dict[str, bytes]]:
        """Convert marked offline KTX2 wrappers to their browser PNG payload."""

        return {
            zone_name: {
                map_type: (
                    extract_fallback_png(texture_bytes)
                    if is_fallback_ktx2(texture_bytes)
                    else texture_bytes
                )
                for map_type, texture_bytes in zone_maps.items()
            }
            for zone_name, zone_maps in compressed_zone_maps.items()
        }

    @staticmethod
    def _payload_size_bytes(
        geometry_bytes: bytes,
        delivery_zone_maps: Dict[str, Dict[str, bytes]],
    ) -> int:
        return len(geometry_bytes) + sum(
            len(texture_bytes)
            for zone_maps in delivery_zone_maps.values()
            for texture_bytes in zone_maps.values()
        )

    async def _fit_texture_budget(
        self,
        geometry_bytes: bytes,
        source_zone_maps: Dict[str, Dict[str, bytes]],
        compressed_zone_maps: Dict[str, Dict[str, bytes]],
    ) -> Tuple[Dict[str, Dict[str, bytes]], Dict[str, Dict[str, bytes]]]:
        """Downsample and recompress PBR maps until the 5MB gate is met.

        Tripo can return large source textures while a local deployment may
        not have ``toktx``/``basisu`` installed, in which case the marked PNG
        KTX2 fallback is delivered. Recompressing the original PNG maps at a
        smaller resolution is deterministic and preserves the PBR channel
        mapping while keeping the strict aggregate budget enforceable.
        """

        delivery_zone_maps = self._delivery_zone_maps(compressed_zone_maps)
        original_total = self._payload_size_bytes(
            geometry_bytes, delivery_zone_maps
        )
        maximum_total = self.settings.QA_MAX_TOTAL_BYTES
        if original_total <= maximum_total:
            return compressed_zone_maps, delivery_zone_maps

        best_compressed = compressed_zone_maps
        best_delivery = delivery_zone_maps
        best_total = original_total
        # Preserve as much detail as possible, then use a compact 128px map
        # before allowing the QA gate to reject an oversized geometry itself.
        target_dimensions = (1024, 768, 512, 384, 256, 128, 64)
        for target_dimension in target_dimensions:
            if not source_zone_maps:
                break
            try:
                candidate_values = await asyncio.gather(
                    *(
                        self._compress_maps(
                            {
                                map_type: self._resize_texture_png(
                                    map_bytes, target_dimension
                                )
                                for map_type, map_bytes in zone_maps.items()
                            }
                        )
                        for zone_maps in source_zone_maps.values()
                    )
                )
            except Exception as exc:
                LOGGER.warning(
                    "Texture budget recompression attempt failed",
                    extra={
                        "event": "texture_budget_recompression_failed",
                        "target_dimension": target_dimension,
                        "error_type": type(exc).__name__,
                    },
                )
                continue

            candidate_compressed = dict(
                zip(source_zone_maps.keys(), candidate_values)
            )
            candidate_delivery = self._delivery_zone_maps(
                candidate_compressed
            )
            candidate_total = self._payload_size_bytes(
                geometry_bytes, candidate_delivery
            )
            if candidate_total < best_total:
                best_compressed = candidate_compressed
                best_delivery = candidate_delivery
                best_total = candidate_total
            LOGGER.info(
                "Texture maps resized for aggregate payload budget",
                extra={
                    "event": "texture_budget_recompressed",
                    "target_dimension": target_dimension,
                    "payload_bytes": candidate_total,
                    "budget_bytes": maximum_total,
                },
            )
            if candidate_total <= maximum_total:
                return candidate_compressed, candidate_delivery

        LOGGER.warning(
            "Texture maps remain above aggregate payload budget after resizing",
            extra={
                "event": "texture_budget_exhausted",
                "original_payload_bytes": original_total,
                "best_payload_bytes": best_total,
                "budget_bytes": maximum_total,
            },
        )
        return best_compressed, best_delivery

    @classmethod
    def _create_procedural_pbr_maps(cls) -> Dict[str, bytes]:
        """Create deterministic neutral material maps independent of input."""

        size = PROCEDURAL_TEXTURE_SIZE
        y_coordinates, x_coordinates = np.mgrid[0:size, 0:size]
        checker = (
            ((x_coordinates // 8 + y_coordinates // 8) % 2) * 2 - 1
        ).astype(np.int16)

        base_color = np.array([126, 92, 68], dtype=np.int16)
        albedo = np.clip(
            base_color.reshape(1, 1, 3)
            + checker[:, :, np.newaxis]
            * np.array([4, 3, 2], dtype=np.int16),
            0,
            255,
        ).astype(np.uint8)

        normal = np.empty((size, size, 3), dtype=np.uint8)
        normal[:, :, 0] = 128
        normal[:, :, 1] = 128
        normal[:, :, 2] = 255

        orm = np.empty((size, size, 3), dtype=np.uint8)
        orm[:, :, 0] = 255
        orm[:, :, 1] = np.where(checker > 0, 210, 202).astype(
            np.uint8
        )
        orm[:, :, 2] = 0
        return {
            "albedo": cls._array_to_png_bytes(albedo),
            "normal": cls._array_to_png_bytes(normal),
            "orm": cls._array_to_png_bytes(orm),
        }

    async def _create_compressed_texture_fallback(
        self,
        original_error: Exception,
        attempt_compression: bool = True,
    ) -> Dict[str, bytes]:
        try:
            procedural_maps = self._create_procedural_pbr_maps()
        except Exception as fallback_error:
            raise PipelineExecutionError(
                "texture_fallback", type(fallback_error).__name__
            ) from fallback_error

        if attempt_compression:
            try:
                return await self._compress_maps(procedural_maps)
            except Exception as compression_error:
                LOGGER.warning(
                    "Procedural texture compression failed; using marked KTX2 "
                    "fixtures",
                    extra={
                        "event": "procedural_texture_compression_failed",
                        "original_error_type": type(original_error).__name__,
                        "compression_error_type": type(
                            compression_error
                        ).__name__,
                        "compression_error_message": str(compression_error),
                    },
                )
        else:
            LOGGER.warning(
                "Texture encoder already failed; using marked procedural KTX2 "
                "fixtures without retry",
                extra={
                    "event": "procedural_texture_direct_fallback",
                    "original_error_type": type(original_error).__name__,
                },
            )
        try:
            return {
                map_type: build_fallback_ktx2(
                    procedural_maps[map_type],
                    width=PROCEDURAL_TEXTURE_SIZE,
                    height=PROCEDURAL_TEXTURE_SIZE,
                    map_type=map_type,
                )
                for map_type in ("albedo", "normal", "orm")
            }
        except Exception as fallback_error:
            raise PipelineExecutionError(
                "texture_fallback", type(fallback_error).__name__
            ) from fallback_error

    @staticmethod
    def _is_internal_fallback_geometry(glb_bytes: bytes) -> bool:
        """Identify only the trusted fallback produced by GeometryGenerator."""

        try:
            validate_glb(glb_bytes)
        except (TypeError, ValueError):
            return False
        return b"Furniture WebAR offline fallback" in glb_bytes

    @staticmethod
    def _normalize_internal_fallback_zone(glb_bytes: bytes) -> bytes:
        """Give the trusted legacy offline fixture its required body zone."""

        validate_glb(glb_bytes)
        json_length, json_type = struct.unpack_from("<II", glb_bytes, 12)
        if json_type != 0x4E4F534A:
            return glb_bytes
        json_end = 20 + json_length
        try:
            document = json.loads(
                glb_bytes[20:json_end]
                .rstrip(b" \t\r\n\x00")
                .decode("utf-8")
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            return glb_bytes
        if not isinstance(document, dict):
            return glb_bytes
        asset = document.get("asset")
        if (
            not isinstance(asset, dict)
            or asset.get("generator")
            != "Furniture WebAR offline fallback"
        ):
            return glb_bytes
        nodes = document.get("nodes")
        if not isinstance(nodes, list):
            return glb_bytes
        if any(
            isinstance(node, dict) and node.get("name") == "zone_body"
            for node in nodes
        ):
            return glb_bytes
        body_node = next(
            (
                node
                for node in nodes
                if isinstance(node, dict)
                and isinstance(node.get("mesh"), int)
            ),
            None,
        )
        if body_node is None:
            return glb_bytes
        body_node["name"] = "zone_body"

        json_payload = json.dumps(
            document, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")
        json_payload += b" " * ((4 - len(json_payload) % 4) % 4)
        remaining_chunks = glb_bytes[json_end:]
        json_chunk = (
            struct.pack("<II", len(json_payload), 0x4E4F534A)
            + json_payload
        )
        total_length = 12 + len(json_chunk) + len(remaining_chunks)
        normalized_glb = (
            b"glTF"
            + struct.pack("<II", 2, total_length)
            + json_chunk
            + remaining_chunks
        )
        validate_glb(normalized_glb)
        LOGGER.warning(
            "Normalized legacy offline GLB to the zone_body contract",
            extra={"event": "offline_glb_zone_normalized"},
        )
        return normalized_glb

    @staticmethod
    def _collect_qa_errors(
        named_results: List[Tuple[str, QAResult]]
    ) -> List[str]:
        errors = []  # type: List[str]
        for gate_name, result in named_results:
            if result.passed:
                continue
            errors.extend(
                "{0}: {1}".format(gate_name, error)
                for error in result.errors
            )
        return errors

    @staticmethod
    def _geometry_zone_names(glb_bytes: bytes) -> List[str]:
        """Return supported runtime zones in stable body/legs order."""

        validate_glb(glb_bytes)
        json_length, json_type = struct.unpack_from("<II", glb_bytes, 12)
        if json_type != 0x4E4F534A:
            return ["zone_body"]
        try:
            document = json.loads(
                glb_bytes[20 : 20 + json_length]
                .rstrip(b" \t\r\n\x00")
                .decode("utf-8")
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            return ["zone_body"]
        names = {
            node.get("name")
            for node in document.get("nodes", [])
            if isinstance(node, dict)
        }
        return [
            zone_name
            for zone_name in ("zone_body", "zone_legs")
            if zone_name in names
        ] or ["zone_body"]

    @staticmethod
    def _has_embedded_pbr_textures(glb_bytes: bytes) -> bool:
        """Detect a usable provider-authored texture graph in a GLB.

        The test is deliberately structural: provenance alone is not enough
        because a provider may return an untextured rescue asset. A base-color
        image plus a normal or metallic/roughness texture is sufficient to
        preserve the embedded material as the initial configurator look.
        """

        if len(glb_bytes) < 20 or glb_bytes[:4] != b"glTF":
            return False
        json_length, json_type = struct.unpack_from("<II", glb_bytes, 12)
        if json_type != 0x4E4F534A:
            return False
        try:
            document = json.loads(
                glb_bytes[20 : 20 + json_length]
                .rstrip(b" \t\r\n\x00")
                .decode("utf-8")
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        if not document.get("images") or not document.get("textures"):
            return False
        for material in document.get("materials", []):
            if not isinstance(material, dict):
                continue
            pbr = material.get("pbrMetallicRoughness")
            if not isinstance(pbr, dict) or "baseColorTexture" not in pbr:
                continue
            if (
                "metallicRoughnessTexture" in pbr
                or "normalTexture" in material
                or "occlusionTexture" in material
            ):
                return True
        return False

    async def _upload_assets(
        self,
        model_id: str,
        geometry_bytes: bytes,
        zone_maps: Dict[str, Dict[str, bytes]],
    ) -> Tuple[str, Dict[str, MaterialConfig]]:
        key_prefix = "models/{0}".format(model_id)
        texture_uploads = []
        upload_keys = []  # type: List[Tuple[str, str]]
        for zone_name in ("zone_body", "zone_legs"):
            if zone_name not in zone_maps:
                continue
            for map_type in ("albedo", "normal", "orm"):
                texture_bytes = zone_maps[zone_name][map_type]
                if texture_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
                    extension = "png"
                    content_type = "image/png"
                else:
                    extension = "ktx2"
                    content_type = "image/ktx2"
                upload_keys.append((zone_name, map_type))
                texture_uploads.append(
                    self.storage_service.upload_bytes(
                        texture_bytes,
                        (
                            "{0}/materials/{1}/{2}.{3}".format(
                                key_prefix,
                                zone_name,
                                map_type,
                                extension,
                            )
                        ),
                        content_type,
                    )
                )
        uploads = (
            self.storage_service.upload_bytes(
                geometry_bytes,
                "{0}/geometry/model.glb".format(key_prefix),
                "model/gltf-binary",
            ),
            *texture_uploads,
        )
        upload_results = await asyncio.gather(*uploads)
        geometry_url = upload_results[0]
        material_urls = {}  # type: Dict[str, Dict[str, str]]
        for (zone_name, map_type), asset_url in zip(
            upload_keys, upload_results[1:]
        ):
            material_urls.setdefault(zone_name, {})[map_type] = asset_url
        return geometry_url, {
            zone_name: MaterialConfig(
                albedo_url=urls["albedo"],
                normal_url=urls["normal"],
                orm_url=urls["orm"],
            )
            for zone_name, urls in material_urls.items()
        }

    async def process_sources(
        self,
        source_images: Sequence[bytes],
        material_category: str = "fabric",
        target_roi_corners_px: Optional[Sequence[Sequence[float]]] = None,
        operator_dimensions: Optional[OperatorDimensions] = None,
        progress_callback: Optional[
            Callable[[str, int, str], None]
        ] = None,
    ) -> ConfiguratorManifest:
        """Process one or more source views and publish a canonical manifest."""

        def report(stage: str, percent: int, message: str) -> None:
            if progress_callback is None:
                return
            try:
                progress_callback(stage, percent, message)
            except Exception:
                LOGGER.exception(
                    "Pipeline progress callback failed",
                    extra={
                        "event": "pipeline_progress_callback_failed",
                        "stage": stage,
                    },
                )

        if not isinstance(source_images, (list, tuple)):
            raise TypeError("source_images must be a list or tuple of bytes")
        if not source_images:
            raise ValueError("source_images must not be empty")
        if len(source_images) > self.settings.MAX_INPUT_VIEWS:
            raise ValueError(
                "source_images exceeds maximum view count of {0}".format(
                    self.settings.MAX_INPUT_VIEWS
                )
            )
        for source_image in source_images:
            if not isinstance(source_image, bytes):
                raise TypeError("each source image must be bytes")
            if not source_image:
                raise ValueError("source image bytes must not be empty")
        normalized_target_roi = None  # type: Optional[np.ndarray]
        if target_roi_corners_px is not None:
            try:
                normalized_target_roi = np.asarray(
                    target_roi_corners_px, dtype=np.float32
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "target_roi_corners_px must contain four numeric points"
                ) from exc
            if (
                normalized_target_roi.shape != (4, 2)
                or not np.all(np.isfinite(normalized_target_roi))
            ):
                raise ValueError(
                    "target_roi_corners_px must have shape (4, 2)"
                )
        if not isinstance(material_category, str) or not material_category.strip():
            raise ValueError("material_category must be a non-empty string")
        if (
            operator_dimensions is not None
            and not isinstance(operator_dimensions, OperatorDimensions)
        ):
            raise TypeError(
                "operator_dimensions must be OperatorDimensions or None"
            )

        normalized_category = material_category.strip().lower()
        model_id = uuid.uuid4().hex
        started_at = time.perf_counter()
        source_count = len(source_images)
        geometry_generation = None  # type: Optional[GeometryGenerationResult]
        operator_calibration = None  # type: Optional[CalibratedAsset]
        report("geometry", 20, "generating three-dimensional geometry")

        try:
            result_method = getattr(
                self.geometry_generator,
                "generate_mesh_from_images_result",
                None,
            )
            if callable(result_method):
                geometry_generation = await result_method(source_images)
                generated_geometry = geometry_generation.glb_bytes
            else:
                multiview_method = getattr(
                    self.geometry_generator,
                    "generate_mesh_from_images",
                    None,
                )
                if callable(multiview_method) and source_count > 1:
                    generated_geometry = await multiview_method(source_images)
                else:
                    generated_geometry = (
                        await self.geometry_generator.generate_mesh_from_image(
                            source_images[0]
                        )
                    )
                geometry_generation = GeometryGenerationResult(
                    glb_bytes=generated_geometry,
                    provider="legacy-adapter",
                    fallback_used=self._is_internal_fallback_geometry(
                        generated_geometry
                    ),
                    source_count=source_count,
                )
        except (TypeError, ValueError) as exc:
            if not self.settings.FALLBACK_TO_MOCK:
                raise
            LOGGER.warning(
                "Source image validation failed; using internal fallback "
                "geometry",
                extra={
                    "event": "invalid_image_geometry_fallback_used",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )
            generated_geometry = build_fallback_sofa_glb()
            geometry_generation = GeometryGenerationResult(
                glb_bytes=generated_geometry,
                provider=FALLBACK_PROVIDER,
                fallback_used=True,
                source_count=source_count,
                provider_errors=(
                    "input validation: {0}".format(type(exc).__name__),
                ),
            )
        except GeometryGenerationError as exc:
            if not self.settings.FALLBACK_TO_MOCK:
                raise PipelineExecutionError(
                    "geometry",
                    "all configured providers failed",
                    diagnostics=exc.provider_errors,
                ) from exc
            LOGGER.exception(
                "All remote geometry providers failed; using the internal "
                "furniture fallback",
                extra={
                    "event": "geometry_provider_chain_fallback_used",
                    "source_count": source_count,
                    "provider_errors": list(exc.provider_errors),
                },
            )
            generated_geometry = build_fallback_sofa_glb()
            geometry_generation = GeometryGenerationResult(
                glb_bytes=generated_geometry,
                provider=FALLBACK_PROVIDER,
                fallback_used=True,
                source_count=source_count,
                provider_errors=tuple(exc.provider_errors),
            )
        except Exception as exc:
            raise PipelineExecutionError(
                "geometry", type(exc).__name__
            ) from exc

        if operator_dimensions is not None:
            report(
                "scale_calibration",
                34,
                "applying exact operator dimensions and ground alignment",
            )
            scale_calibrator = ScaleCalibrator()
            try:
                operator_calibration = scale_calibrator.calibrate(
                    generated_geometry,
                    length_cm=operator_dimensions.length,
                    width_cm=operator_dimensions.width,
                    height_cm=operator_dimensions.height,
                )
            except Exception as exc:
                if (
                    not self.settings.FALLBACK_TO_MOCK
                    or geometry_generation.fallback_used
                ):
                    raise PipelineExecutionError(
                        "scale_calibration", type(exc).__name__
                    ) from exc
                LOGGER.exception(
                    "Provider geometry could not be metric calibrated; "
                    "switching to the furniture fallback",
                    extra={
                        "event": "metric_calibration_provider_fallback",
                        "provider": geometry_generation.provider,
                        "error_type": type(exc).__name__,
                    },
                )
                provider_errors = list(
                    geometry_generation.provider_errors[-15:]
                )
                provider_errors.append(
                    "operator scale calibration failed: {0}".format(
                        type(exc).__name__
                    )
                )
                generated_geometry = build_fallback_sofa_glb()
                geometry_generation = GeometryGenerationResult(
                    glb_bytes=generated_geometry,
                    provider=FALLBACK_PROVIDER,
                    fallback_used=True,
                    source_count=source_count,
                    provider_errors=tuple(provider_errors),
                )
                try:
                    operator_calibration = scale_calibrator.calibrate(
                        generated_geometry,
                        length_cm=operator_dimensions.length,
                        width_cm=operator_dimensions.width,
                        height_cm=operator_dimensions.height,
                    )
                except Exception as fallback_error:
                    raise PipelineExecutionError(
                        "scale_calibration",
                        type(fallback_error).__name__,
                    ) from fallback_error
            generated_geometry = operator_calibration.glb_bytes

        report("zoning", 40, "zoning and optimizing geometry")
        is_internal_fallback = self._is_internal_fallback_geometry(
            generated_geometry
        )
        try:
            processed_geometry = await self.blender_pipeline.process_glb(
                generated_geometry
            )
            processed_geometry = self._normalize_internal_fallback_zone(
                processed_geometry
            )
        except Exception as exc:
            if not is_internal_fallback:
                raise PipelineExecutionError(
                    "blender", type(exc).__name__
                ) from exc
            LOGGER.warning(
                "Blender rejected internal fallback geometry; using normalized "
                "fallback directly",
                extra={
                    "event": "blender_internal_fallback_passthrough",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )
            processed_geometry = self._normalize_internal_fallback_zone(
                generated_geometry
            )

        try:
            dimensions = extract_glb_dimensions(processed_geometry)
        except Exception as exc:
            raise PipelineExecutionError(
                "dimensions", type(exc).__name__
            ) from exc
        report("dimensions", 55, "validating metric dimensions")
        uniform_scale_factor = None  # type: Optional[float]
        metric_scale_source = None  # type: Optional[str]
        scale_qa_result = None  # type: Optional[QAResult]
        if operator_dimensions is not None:
            metric_scale_source = "operator_dimensions"
            scale_qa_result = self.qa_validator.validate_dimensions(
                processed_geometry, operator_dimensions
            )
            if not scale_qa_result.passed:
                LOGGER.warning(
                    "Final geometry exceeds operator scale tolerance",
                    extra={
                        "event": "operator_scale_qa_warning",
                        "scale_errors": list(scale_qa_result.errors),
                        "scale_metrics": scale_qa_result.metrics,
                    },
                )
        elif normalized_target_roi is not None:
            try:
                source_rgb = self._decode_source_image(source_images[0])
                source_bgr = cv2.cvtColor(source_rgb, cv2.COLOR_RGB2BGR)
                calibrator = A4Calibrator()
                a4_corners = calibrator.detect_a4_corners(source_bgr)
                if a4_corners is None:
                    raise ValueError("A4 reference was not detected")
                homography = calibrator.compute_homography(a4_corners)
                footprint_axes_cm = calibrator.calculate_floor_dimensions(
                    normalized_target_roi, homography
                )
                target_width_cm = max(footprint_axes_cm)
                uniform_scale_factor = calibrator.compute_uniform_scale_guard(
                    target_width_cm,
                    dimensions.width_m * 100.0,
                )
                processed_geometry = apply_uniform_scale_to_glb(
                    processed_geometry, uniform_scale_factor
                )
                dimensions = extract_glb_dimensions(processed_geometry)
                metric_scale_source = "a4_floor_homography"
                LOGGER.info(
                    "Applied A4-derived uniform geometry scale",
                    extra={
                        "event": "a4_uniform_scale_applied",
                        "scale_factor": uniform_scale_factor,
                        "target_width_cm": target_width_cm,
                    },
                )
            except Exception as exc:
                LOGGER.warning(
                    "A4 metric calibration was not applied",
                    extra={
                        "event": "a4_uniform_scale_skipped",
                        "error_type": type(exc).__name__,
                        "error_message": str(exc),
                    },
                )
        elif (
            geometry_generation.provider == "tripo3d"
            and self.settings.TRIPO3D_AUTO_SIZE
        ):
            # This is a provider estimate, not a metrology result. Keeping the
            # source explicit lets the UI/operator distinguish it from exact
            # operator or planar-marker calibration.
            metric_scale_source = "provider_auto_size"

        zone_names = self._geometry_zone_names(processed_geometry)
        material_mode = "external_maps"
        if (
            self.settings.PRESERVE_PROVIDER_PBR
            and not geometry_generation.fallback_used
            and self._has_embedded_pbr_textures(processed_geometry)
        ):
            material_mode = "embedded_pbr"
        event_loop = asyncio.get_running_loop()
        report("materials", 62, "extracting PBR material maps")
        source_zone_maps = {}  # type: Dict[str, Dict[str, bytes]]
        try:
            zone_pbr_maps = {}  # type: Dict[str, Dict[str, bytes]]
            if material_mode == "embedded_pbr":
                # A full product photograph is not a tileable material sample.
                # Keep Tripo's baked multi-view PBR in the GLB and publish tiny
                # neutral maps only to satisfy the material-override contract.
                # The viewer will load these maps only after an explicit user
                # material selection.
                procedural_maps = self._create_procedural_pbr_maps()
                zone_pbr_maps = {
                    zone_name: dict(procedural_maps)
                    for zone_name in zone_names
                }
                LOGGER.info(
                    "Preserving embedded provider PBR textures",
                    extra={
                        "event": "provider_embedded_pbr_preserved",
                        "provider": geometry_generation.provider,
                        "zone_names": zone_names,
                    },
                )
            else:
                # PBR extraction is CPU- and memory-intensive at 2K resolution.
                # Process zones serially so a 2 GB backend container does not
                # allocate two complete LAB/normal/ORM working sets at once.
                for zone_index, zone_name in enumerate(zone_names):
                    if zone_index:
                        report(
                            "materials",
                            min(75, 62 + int(13 * zone_index / len(zone_names))),
                            "extracting PBR map for {0}".format(zone_name),
                        )
                    zone_pbr_maps[zone_name] = await event_loop.run_in_executor(
                        None,
                        self._extract_pbr_maps,
                        source_images[0],
                        normalized_category,
                        "legs" if zone_name == "zone_legs" else "body",
                    )
            source_zone_maps = zone_pbr_maps
        except Exception as exc:
            LOGGER.exception(
                "PBR material extraction failed",
                extra={
                    "event": "texture_pipeline_failed",
                    "stage": "extraction",
                    "error_type": type(exc).__name__,
                    "zone_names": zone_names,
                },
            )
            if not self.settings.FALLBACK_TO_MOCK:
                raise PipelineExecutionError(
                    "texture", type(exc).__name__
                ) from exc
            LOGGER.warning(
                "Texture stage failed; using procedural PBR fallback",
                extra={
                    "event": "texture_pipeline_fallback_used",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )
            procedural_maps = self._create_procedural_pbr_maps()
            source_zone_maps = {
                zone_name: dict(procedural_maps)
                for zone_name in zone_names
            }
            fallback_maps = await self._create_compressed_texture_fallback(exc)
            compressed_zone_maps = {
                zone_name: dict(fallback_maps) for zone_name in zone_names
            }
        else:
            try:
                compressed_values = await asyncio.gather(
                    *(
                        self._compress_maps(zone_pbr_maps[zone_name])
                        for zone_name in zone_names
                    )
                )
                compressed_zone_maps = dict(
                    zip(zone_names, compressed_values)
                )
            except Exception as exc:
                LOGGER.exception(
                    "PBR texture compression failed",
                    extra={
                        "event": "texture_pipeline_failed",
                        "stage": "compression",
                        "error_type": type(exc).__name__,
                        "zone_names": zone_names,
                    },
                )
                if not self.settings.FALLBACK_TO_MOCK:
                    raise PipelineExecutionError(
                        "texture", type(exc).__name__
                    ) from exc
                LOGGER.warning(
                    "Texture compression failed; using procedural PBR fallback",
                    extra={
                        "event": "texture_compression_fallback_used",
                        "error_type": type(exc).__name__,
                        "error_message": str(exc),
                    },
                )
                fallback_maps = (
                    await self._create_compressed_texture_fallback(
                        exc,
                        attempt_compression=False,
                    )
                )
                compressed_zone_maps = {
                    zone_name: dict(fallback_maps)
                    for zone_name in zone_names
                }

        report("quality", 80, "validating WebAR delivery budget")
        compressed_zone_maps, delivery_zone_maps = (
            await self._fit_texture_budget(
                processed_geometry,
                source_zone_maps,
                compressed_zone_maps,
            )
        )
        geometry_result = self.qa_validator.validate_geometry(
            processed_geometry
        )
        texture_results = [
            (
                "texture_{0}_{1}".format(zone_name, map_type),
                self.qa_validator.validate_texture(
                    delivery_zone_maps[zone_name][map_type]
                ),
            )
            for zone_name in zone_names
            for map_type in ("albedo", "normal", "orm")
        ]
        total_bytes = len(processed_geometry) + sum(
            len(texture_bytes)
            for zone_maps in delivery_zone_maps.values()
            for texture_bytes in zone_maps.values()
        )
        budget_result = self.qa_validator.validate_total_budget(total_bytes)
        qa_results = [
            ("geometry", geometry_result),
            *texture_results,
            ("aggregate_budget", budget_result),
        ]
        qa_errors = self._collect_qa_errors(qa_results)
        if (
            qa_errors
            and not geometry_generation.fallback_used
            and self.settings.FALLBACK_TO_MOCK
        ):
            rejected_errors = list(qa_errors)
            LOGGER.warning(
                "Provider geometry failed delivery QA; switching to the "
                "explicit furniture fallback: %s",
                "; ".join(rejected_errors),
                extra={
                    "event": "provider_geometry_qa_fallback",
                    "model_id": model_id,
                    "provider": geometry_generation.provider,
                    "qa_errors": rejected_errors,
                },
            )
            fallback_geometry = build_fallback_sofa_glb()
            if operator_dimensions is not None:
                try:
                    operator_calibration = ScaleCalibrator().calibrate(
                        fallback_geometry,
                        length_cm=operator_dimensions.length,
                        width_cm=operator_dimensions.width,
                        height_cm=operator_dimensions.height,
                    )
                    fallback_geometry = operator_calibration.glb_bytes
                except Exception as exc:
                    raise PipelineExecutionError(
                        "scale_calibration", type(exc).__name__
                    ) from exc
            calibrated_fallback_source = fallback_geometry
            try:
                fallback_geometry = (
                    await self.blender_pipeline.process_glb(
                        fallback_geometry
                    )
                )
            except Exception as exc:
                LOGGER.warning(
                    "Blender rejected the QA rescue fixture; using the "
                    "normalized source fixture",
                    extra={
                        "event": "qa_rescue_blender_passthrough",
                        "error_type": type(exc).__name__,
                        "error_message": str(exc),
                    },
                )
                fallback_geometry = calibrated_fallback_source
            fallback_geometry = self._normalize_internal_fallback_zone(
                fallback_geometry
            )
            fallback_zone_names = self._geometry_zone_names(
                fallback_geometry
            )
            texture_template = dict(
                next(iter(delivery_zone_maps.values()))
            )
            delivery_zone_maps = {
                zone_name: dict(
                    delivery_zone_maps.get(zone_name, texture_template)
                )
                for zone_name in fallback_zone_names
            }
            zone_names = fallback_zone_names
            material_mode = "external_maps"
            processed_geometry = fallback_geometry
            dimensions = extract_glb_dimensions(processed_geometry)
            metric_scale_source = (
                "operator_dimensions"
                if operator_dimensions is not None
                else None
            )
            uniform_scale_factor = None
            if operator_dimensions is not None:
                scale_qa_result = self.qa_validator.validate_dimensions(
                    processed_geometry, operator_dimensions
                )
            provider_errors = list(
                geometry_generation.provider_errors[-15:]
            )
            provider_errors.append(
                "provider output rejected by delivery QA: {0}".format(
                    "; ".join(rejected_errors)[:240]
                )
            )
            geometry_generation = GeometryGenerationResult(
                glb_bytes=processed_geometry,
                provider=FALLBACK_PROVIDER,
                fallback_used=True,
                source_count=source_count,
                provider_errors=tuple(provider_errors),
            )
            geometry_result = self.qa_validator.validate_geometry(
                processed_geometry
            )
            texture_results = [
                (
                    "texture_{0}_{1}".format(zone_name, map_type),
                    self.qa_validator.validate_texture(
                        delivery_zone_maps[zone_name][map_type]
                    ),
                )
                for zone_name in zone_names
                for map_type in ("albedo", "normal", "orm")
            ]
            total_bytes = len(processed_geometry) + sum(
                len(texture_bytes)
                for zone_maps in delivery_zone_maps.values()
                for texture_bytes in zone_maps.values()
            )
            budget_result = self.qa_validator.validate_total_budget(
                total_bytes
            )
            qa_results = [
                ("geometry", geometry_result),
                *texture_results,
                ("aggregate_budget", budget_result),
            ]
            qa_errors = self._collect_qa_errors(qa_results)

        if qa_errors:
            LOGGER.warning(
                "Pipeline assets failed QA: %s",
                "; ".join(qa_errors),
                extra={
                    "event": "pipeline_qa_failed",
                    "model_id": model_id,
                    "qa_errors": qa_errors,
                    "total_bytes": total_bytes,
                },
            )
            raise PipelineQAFailure(qa_errors)

        report("storage", 90, "publishing geometry and material assets")
        try:
            geometry_url, zone_materials = await self._upload_assets(
                model_id, processed_geometry, delivery_zone_maps
            )
        except Exception as exc:
            raise PipelineExecutionError(
                "storage", type(exc).__name__
            ) from exc

        usdz_url = None  # type: Optional[str]
        should_export_usdz = (
            self.ar_export_service is not None
            and (
                self.settings.ENABLE_USDZ_EXPORT
                or operator_dimensions is not None
            )
        )
        if should_export_usdz:
            report("usdz", 94, "exporting calibrated Apple Quick Look asset")
            try:
                usdz_result = await self.ar_export_service.export_glb(
                    processed_geometry
                )
                if not usdz_result.fallback_used:
                    usdz_url = await self.storage_service.upload_bytes(
                        usdz_result.data,
                        "models/{0}/geometry/model.usdz".format(
                            model_id
                        ),
                        "model/vnd.usdz+zip",
                    )
                else:
                    LOGGER.warning(
                        "USDZ fallback fixture was not published for product",
                        extra={
                            "event": "pipeline_usdz_fixture_skipped",
                            "model_id": model_id,
                        },
                    )
            except Exception as exc:
                LOGGER.exception(
                    "Calibrated USDZ export failed; GLB remains available",
                    extra={
                        "event": "pipeline_usdz_export_failed",
                        "model_id": model_id,
                        "error_type": type(exc).__name__,
                    },
                )

        scale_qa_metadata = None  # type: Optional[ScaleQAMetadata]
        qa_status = "passed"
        if (
            operator_dimensions is not None
            and scale_qa_result is not None
            and operator_calibration is not None
        ):
            variance_metrics = scale_qa_result.metrics.get(
                "variance_ratios", {}
            )
            scale_qa_metadata = ScaleQAMetadata(
                tolerance_ratio=self.settings.QA_SCALE_TOLERANCE_RATIO,
                within_tolerance=scale_qa_result.passed,
                expected_dimensions=PhysicalDimensions(
                    width_m=operator_dimensions.length_m,
                    height_m=operator_dimensions.height_m,
                    depth_m=operator_dimensions.width_m,
                ),
                measured_dimensions=PhysicalDimensions(
                    **dimensions.as_dict()
                ),
                variance_ratios=DimensionVarianceRatios(
                    width_ratio=float(
                        variance_metrics.get("width_m", 0.0)
                    ),
                    height_ratio=float(
                        variance_metrics.get("height_m", 0.0)
                    ),
                    depth_ratio=float(
                        variance_metrics.get("depth_m", 0.0)
                    ),
                ),
                ground_axis="Y",
                ground_offset_m=float(
                    scale_qa_result.metrics.get("ground_offset_m", 0.0)
                ),
                axis_scale_factors=list(
                    operator_calibration.scale_factors
                ),
            )
            if not scale_qa_result.passed:
                qa_status = "scale_warning"

        manifest = ConfiguratorManifest(
            model_id=model_id,
            geometry_url=geometry_url,
            usdz_url=usdz_url,
            dimensions=PhysicalDimensions(**dimensions.as_dict()),
            geometry_provenance=GeometryProvenance(
                provider=geometry_generation.provider,
                fallback_used=geometry_generation.fallback_used,
                source_count=geometry_generation.source_count,
                provider_errors=list(geometry_generation.provider_errors),
                metric_scale_source=metric_scale_source,
                uniform_scale_factor=uniform_scale_factor,
            ),
            material_mode=material_mode,
            zones=zone_materials,
            payload_size_mb=round(
                total_bytes / float(1024 * 1024), 6
            ),
            qa_passed=True,
            qa_status=qa_status,
            scale_qa=scale_qa_metadata,
        )
        try:
            await self.storage_service.upload_bytes(
                manifest.model_dump_json().encode("utf-8"),
                "manifests/{0}.json".format(model_id),
                "application/json",
            )
        except Exception as exc:
            raise PipelineExecutionError(
                "manifest_storage", type(exc).__name__
            ) from exc
        report("manifest", 98, "publishing configurator manifest")
        LOGGER.info(
            "Configurator pipeline completed",
            extra={
                "event": "pipeline_completed",
                "model_id": model_id,
                "payload_bytes": total_bytes,
                "geometry_provider": geometry_generation.provider,
                "geometry_fallback_used": geometry_generation.fallback_used,
                "source_count": source_count,
                "zones": zone_names,
                "duration_ms": round(
                    (time.perf_counter() - started_at) * 1000.0, 3
                ),
            },
        )
        return manifest

    async def process(
        self,
        image_bytes: bytes,
        material_category: str = "fabric",
    ) -> ConfiguratorManifest:
        """Backward-compatible single-image pipeline operation."""

        return await self.process_sources(
            [image_bytes], material_category=material_category
        )

    async def process_image(
        self,
        image_bytes: bytes,
        material_category: str = "fabric",
    ) -> ConfiguratorManifest:
        """Named alias for callers that prefer an explicit source operation."""

        return await self.process(
            image_bytes, material_category=material_category
        )


__all__ = [
    "PipelineExecutionError",
    "PipelineOrchestrator",
    "PipelineQAFailure",
]
