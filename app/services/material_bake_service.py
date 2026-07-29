"""Bake configured zone colors and PBR textures into a publishable GLB."""

import asyncio
import base64
import copy
import hashlib
import io
import json
import logging
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

import httpx
from PIL import Image as PillowImage
from PIL import ImageOps, UnidentifiedImageError
from pygltflib import (
    GLTF2,
    Image as GLTFImage,
    Material,
    NormalMaterialTexture,
    OcclusionTextureInfo,
    PbrMetallicRoughness,
    Texture,
    TextureInfo,
)

from app.config import Settings
from app.schemas.ar_bake import (
    BakeConfiguredAssetRequest,
    BakedAssetResponse,
    ZoneMaterialOverride,
)
from app.schemas.manifest import (
    ConfiguratorManifest,
    GeometryProvenance,
    MaterialConfig,
)
from app.services.ar_export_service import ARExportService
from app.services.geometry_service import validate_glb
from app.services.qa_validator import QAGateValidator
from app.services.storage_service import StorageService


LOGGER = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
KTX2_MAGIC = b"\xABKTX 20\xBB\r\n\x1A\n"


class MaterialBakeError(RuntimeError):
    """Raised when a configured asset cannot be safely published."""


class MaterialBakeService:
    """Create immutable, content-addressed material variants for WebAR."""

    def __init__(
        self,
        storage_service: StorageService,
        ar_export_service: ARExportService,
        settings: Optional[Settings] = None,
        qa_validator: Optional[QAGateValidator] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.settings = settings or Settings()
        self.storage_service = storage_service
        self.ar_export_service = ar_export_service
        self.qa_validator = qa_validator or QAGateValidator(
            settings=self.settings
        )
        self._owns_http_client = http_client is None
        self._http_client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
                read=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
                write=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
                pool=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
            ),
            follow_redirects=True,
            headers={"User-Agent": "Furniture-WebAR-Material-Bake/1.0"},
        )
        self._storage_directory = (
            StorageService.resolve_local_storage_dir(
                Path(self.settings.LOCAL_STORAGE_DIR)
            )
        )

    async def aclose(self) -> None:
        if self._owns_http_client:
            await self._http_client.aclose()

    @staticmethod
    def _origin(url: str) -> str:
        parsed = urlparse(url)
        return "{0}://{1}".format(
            parsed.scheme.lower(), parsed.netloc.lower()
        )

    async def _download_bytes(
        self,
        url: str,
        maximum_bytes: int,
        allowed_origins: Optional[Set[str]] = None,
    ) -> bytes:
        if allowed_origins is not None:
            if self._origin(url) not in allowed_origins:
                raise MaterialBakeError(
                    "texture URL origin is not allowed for server-side fetch"
                )
        try:
            response = await self._http_client.get(url)
        except httpx.TimeoutException as exc:
            raise MaterialBakeError("asset download timed out") from exc
        except httpx.HTTPError as exc:
            raise MaterialBakeError(
                "asset download failed: {0}".format(type(exc).__name__)
            ) from exc
        if allowed_origins is not None:
            if self._origin(str(response.url)) not in allowed_origins:
                raise MaterialBakeError(
                    "asset redirect left the allowed origin set"
                )
        if not response.is_success:
            raise MaterialBakeError(
                "asset download returned HTTP {0}".format(
                    response.status_code
                )
            )
        declared_size = int(response.headers.get("content-length") or 0)
        if declared_size > maximum_bytes:
            raise MaterialBakeError(
                "asset exceeds the configured byte limit"
            )
        data = bytes(response.content)
        if not data or len(data) > maximum_bytes:
            raise MaterialBakeError(
                "asset is empty or exceeds the configured byte limit"
            )
        return data

    async def _load_manifest(
        self, model_id: str
    ) -> ConfiguratorManifest:
        local_path = (
            self._storage_directory
            / "manifests"
            / "{0}.json".format(model_id)
        )
        try:
            data = await asyncio.get_running_loop().run_in_executor(
                None, local_path.read_bytes
            )
        except FileNotFoundError:
            public_base = self.settings.R2_PUBLIC_BASE_URL
            if not public_base:
                raise MaterialBakeError("source manifest was not found")
            data = await self._download_bytes(
                "{0}/manifests/{1}.json".format(
                    public_base.rstrip("/"), model_id
                ),
                1024 * 1024,
            )
        except OSError as exc:
            raise MaterialBakeError(
                "source manifest could not be read"
            ) from exc
        try:
            manifest = ConfiguratorManifest.model_validate_json(data)
        except ValueError as exc:
            raise MaterialBakeError(
                "source manifest is invalid"
            ) from exc
        if manifest.model_id != model_id:
            raise MaterialBakeError(
                "source manifest model identifier does not match"
            )
        return manifest

    async def _load_geometry(
        self, manifest: ConfiguratorManifest
    ) -> bytes:
        local_path = (
            self._storage_directory
            / "models"
            / manifest.model_id
            / "geometry"
            / "model.glb"
        )
        try:
            data = await asyncio.get_running_loop().run_in_executor(
                None, local_path.read_bytes
            )
        except FileNotFoundError:
            data = await self._download_bytes(
                manifest.geometry_url,
                self.settings.MAX_GENERATED_GLB_BYTES,
            )
        except OSError as exc:
            raise MaterialBakeError(
                "source geometry could not be read"
            ) from exc
        try:
            validate_glb(data, self.settings.MAX_GENERATED_GLB_BYTES)
        except (TypeError, ValueError) as exc:
            raise MaterialBakeError("source geometry is invalid") from exc
        return data

    def _normalize_texture(self, data: bytes) -> Tuple[bytes, str]:
        if data.startswith(KTX2_MAGIC):
            return data, "image/ktx2"
        try:
            with PillowImage.open(io.BytesIO(data)) as opened:
                opened.load()
                image = ImageOps.exif_transpose(opened).convert("RGB")
                maximum = self.settings.MAX_TEXTURE_SIZE
                if image.width > maximum or image.height > maximum:
                    resampling = getattr(
                        PillowImage, "Resampling", PillowImage
                    ).LANCZOS
                    image.thumbnail((maximum, maximum), resampling)
                output = io.BytesIO()
                image.save(output, format="PNG", optimize=True)
                image.close()
                return output.getvalue(), "image/png"
        except (
            PillowImage.DecompressionBombError,
            PillowImage.DecompressionBombWarning,
            UnidentifiedImageError,
            OSError,
        ) as exc:
            raise MaterialBakeError(
                "texture override is not a supported raster image"
            ) from exc

    async def _load_override_textures(
        self, overrides: Dict[str, ZoneMaterialOverride]
    ) -> Dict[str, Dict[str, Tuple[bytes, str]]]:
        allowed_origins = {
            origin.lower()
            for origin in self.settings.ar_bake_allowed_asset_origins
        }
        requests = []  # type: List[Tuple[str, str, str]]
        for zone_name, override in overrides.items():
            for map_name, url in (
                ("albedo", override.albedo_url),
                ("normal", override.normal_url),
                ("orm", override.orm_url),
            ):
                if url:
                    requests.append((zone_name, map_name, url))

        async def fetch(
            zone_name: str, map_name: str, url: str
        ) -> Tuple[str, str, bytes, str]:
            data = await self._download_bytes(
                url,
                self.settings.AR_BAKE_MAX_TEXTURE_BYTES,
                allowed_origins=allowed_origins,
            )
            normalized, mime_type = (
                await asyncio.get_running_loop().run_in_executor(
                    None, self._normalize_texture, data
                )
            )
            return zone_name, map_name, normalized, mime_type

        loaded = await asyncio.gather(
            *(fetch(*request) for request in requests)
        )
        result = {}  # type: Dict[str, Dict[str, Tuple[bytes, str]]]
        for zone_name, map_name, data, mime_type in loaded:
            result.setdefault(zone_name, {})[map_name] = (
                data,
                mime_type,
            )
        return result

    @staticmethod
    def _hex_color(color: str) -> List[float]:
        return [
            int(color[1:3], 16) / 255.0,
            int(color[3:5], 16) / 255.0,
            int(color[5:7], 16) / 255.0,
            1.0,
        ]

    @staticmethod
    def _descendant_meshes(gltf: GLTF2, root_index: int) -> List[int]:
        mesh_indices = []  # type: List[int]
        visited = set()  # type: Set[int]
        pending = [root_index]
        while pending:
            node_index = pending.pop()
            if node_index in visited or node_index >= len(gltf.nodes):
                continue
            visited.add(node_index)
            node = gltf.nodes[node_index]
            if node.mesh is not None:
                mesh_indices.append(node.mesh)
            pending.extend(node.children or [])
        return list(dict.fromkeys(mesh_indices))

    @staticmethod
    def _append_texture(
        gltf: GLTF2, data: bytes, mime_type: str
    ) -> int:
        encoded = base64.b64encode(data).decode("ascii")
        image_index = len(gltf.images)
        gltf.images.append(
            GLTFImage(
                uri="data:{0};base64,{1}".format(mime_type, encoded),
                mimeType=mime_type,
            )
        )
        if mime_type == "image/ktx2":
            gltf.textures.append(
                Texture(
                    source=None,
                    extensions={
                        "KHR_texture_basisu": {"source": image_index}
                    },
                )
            )
            extensions_used = list(gltf.extensionsUsed or [])
            if "KHR_texture_basisu" not in extensions_used:
                extensions_used.append("KHR_texture_basisu")
            gltf.extensionsUsed = extensions_used
        else:
            gltf.textures.append(Texture(source=image_index))
        return len(gltf.textures) - 1

    def _bake_sync(
        self,
        source_glb: bytes,
        overrides: Dict[str, ZoneMaterialOverride],
        textures: Dict[str, Dict[str, Tuple[bytes, str]]],
    ) -> bytes:
        try:
            gltf = GLTF2.load_from_bytes(source_glb)
        except Exception as exc:
            raise MaterialBakeError(
                "source GLB could not be parsed"
            ) from exc
        gltf.materials = list(gltf.materials or [])
        gltf.images = list(gltf.images or [])
        gltf.textures = list(gltf.textures or [])

        for zone_name, override in overrides.items():
            node_indices = [
                index
                for index, node in enumerate(gltf.nodes or [])
                if (node.name or "").strip().lower() == zone_name
            ]
            if not node_indices:
                raise MaterialBakeError(
                    "geometry does not contain requested zone {0}".format(
                        zone_name
                    )
                )
            mesh_indices = []  # type: List[int]
            for node_index in node_indices:
                mesh_indices.extend(
                    self._descendant_meshes(gltf, node_index)
                )
            mesh_indices = list(dict.fromkeys(mesh_indices))
            if not mesh_indices:
                raise MaterialBakeError(
                    "requested zone contains no mesh primitives"
                )

            zone_textures = textures.get(zone_name, {})
            texture_indices = {
                map_name: self._append_texture(
                    gltf, texture_data[0], texture_data[1]
                )
                for map_name, texture_data in zone_textures.items()
            }
            for mesh_index in mesh_indices:
                mesh = gltf.meshes[mesh_index]
                for primitive in mesh.primitives:
                    if primitive.material is None:
                        material = Material(
                            pbrMetallicRoughness=PbrMetallicRoughness()
                        )
                    else:
                        material = copy.deepcopy(
                            gltf.materials[primitive.material]
                        )
                    if material.pbrMetallicRoughness is None:
                        material.pbrMetallicRoughness = (
                            PbrMetallicRoughness()
                        )
                    pbr = material.pbrMetallicRoughness
                    if override.color:
                        pbr.baseColorFactor = self._hex_color(
                            override.color
                        )
                    if "albedo" in texture_indices:
                        pbr.baseColorTexture = TextureInfo(
                            index=texture_indices["albedo"]
                        )
                    if "normal" in texture_indices:
                        material.normalTexture = NormalMaterialTexture(
                            index=texture_indices["normal"]
                        )
                    if "orm" in texture_indices:
                        orm_index = texture_indices["orm"]
                        pbr.metallicRoughnessTexture = TextureInfo(
                            index=orm_index
                        )
                        material.occlusionTexture = OcclusionTextureInfo(
                            index=orm_index
                        )
                    material.name = "{0}_configured".format(zone_name)
                    gltf.materials.append(material)
                    primitive.material = len(gltf.materials) - 1

        try:
            baked = b"".join(gltf.save_to_bytes())
            validate_glb(
                baked, self.settings.MAX_GENERATED_GLB_BYTES
            )
        except Exception as exc:
            raise MaterialBakeError(
                "configured GLB could not be serialized"
            ) from exc
        return baked

    @staticmethod
    def _material_config(
        source: MaterialConfig, override: ZoneMaterialOverride
    ) -> MaterialConfig:
        return MaterialConfig(
            albedo_url=override.albedo_url or source.albedo_url,
            normal_url=override.normal_url or source.normal_url,
            orm_url=override.orm_url or source.orm_url,
        )

    async def bake(
        self, request: BakeConfiguredAssetRequest
    ) -> BakedAssetResponse:
        source_manifest = await self._load_manifest(request.model_id)
        unknown_zones = set(request.zones).difference(
            source_manifest.zones
        )
        if unknown_zones:
            raise MaterialBakeError(
                "unknown material zone: {0}".format(
                    sorted(unknown_zones)[0]
                )
            )
        digest_input = json.dumps(
            {
                "model_id": request.model_id,
                "zones": {
                    zone_name: override.model_dump(
                        mode="json", exclude_none=True
                    )
                    for zone_name, override in sorted(
                        request.zones.items()
                    )
                },
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        baked_id = "baked_{0}".format(
            hashlib.sha256(digest_input).hexdigest()[:24]
        )
        existing_path = (
            self._storage_directory
            / "manifests"
            / "{0}.json".format(baked_id)
        )
        try:
            existing = await asyncio.get_running_loop().run_in_executor(
                None, existing_path.read_bytes
            )
        except (FileNotFoundError, OSError):
            existing = None
        if existing:
            try:
                manifest = ConfiguratorManifest.model_validate_json(
                    existing
                )
            except ValueError:
                manifest = None
            if manifest is not None:
                return BakedAssetResponse(
                    model_id=manifest.model_id,
                    geometry_url=manifest.geometry_url,
                    usdz_url=manifest.usdz_url,
                    manifest=manifest,
                )

        source_geometry = await self._load_geometry(source_manifest)
        textures = await self._load_override_textures(request.zones)
        baked_geometry = await asyncio.get_running_loop().run_in_executor(
            None,
            self._bake_sync,
            source_geometry,
            request.zones,
            textures,
        )
        geometry_qa = self.qa_validator.validate_geometry(baked_geometry)
        budget_qa = self.qa_validator.validate_total_budget(
            len(baked_geometry)
        )
        if not geometry_qa.passed or not budget_qa.passed:
            raise MaterialBakeError(
                "configured asset failed QA: {0}".format(
                    "; ".join(
                        list(geometry_qa.errors)
                        + list(budget_qa.errors)
                    )
                )
            )

        geometry_url = await self.storage_service.upload_bytes(
            baked_geometry,
            "models/{0}.glb".format(baked_id),
            "model/gltf-binary",
        )
        usdz_url = None  # type: Optional[str]
        try:
            usdz_result = await self.ar_export_service.export_glb(
                baked_geometry
            )
        except Exception:
            LOGGER.exception(
                "Configured USDZ export failed; GLB remains publishable",
                extra={
                    "event": "material_bake_usdz_failed",
                    "model_id": baked_id,
                },
            )
        else:
            if not usdz_result.fallback_used:
                usdz_url = await self.storage_service.upload_bytes(
                    usdz_result.data,
                    "models/{0}.usdz".format(baked_id),
                    "model/vnd.usdz+zip",
                )
            else:
                LOGGER.warning(
                    "USDZ fixture was not published for configured asset",
                    extra={
                        "event": "material_bake_usdz_fixture_skipped",
                        "model_id": baked_id,
                    },
                )

        baked_zones = {
            zone_name: self._material_config(
                source_material,
                request.zones.get(
                    zone_name,
                    ZoneMaterialOverride(color="#ffffff"),
                ),
            )
            for zone_name, source_material in source_manifest.zones.items()
        }
        source_provenance = source_manifest.geometry_provenance
        manifest = ConfiguratorManifest(
            model_id=baked_id,
            geometry_url=geometry_url,
            usdz_url=usdz_url,
            dimensions=source_manifest.dimensions,
            geometry_provenance=GeometryProvenance(
                provider="material-bake:{0}".format(
                    source_provenance.provider
                    if source_provenance is not None
                    else "stored-model"
                )[:200],
                fallback_used=(
                    source_provenance.fallback_used
                    if source_provenance is not None
                    else False
                ),
                source_count=(
                    source_provenance.source_count
                    if source_provenance is not None
                    else 1
                ),
                provider_errors=(
                    source_provenance.provider_errors
                    if source_provenance is not None
                    else []
                ),
                metric_scale_source=(
                    source_provenance.metric_scale_source
                    if source_provenance is not None
                    else None
                ),
                uniform_scale_factor=(
                    source_provenance.uniform_scale_factor
                    if source_provenance is not None
                    else None
                ),
            ),
            zones=baked_zones,
            payload_size_mb=round(
                len(baked_geometry) / float(1024 * 1024), 6
            ),
            qa_passed=True,
            qa_status=source_manifest.qa_status,
            scale_qa=source_manifest.scale_qa,
        )
        await self.storage_service.upload_bytes(
            manifest.model_dump_json().encode("utf-8"),
            "manifests/{0}.json".format(baked_id),
            "application/json",
        )
        LOGGER.info(
            "Configured WebAR asset published",
            extra={
                "event": "material_bake_completed",
                "source_model_id": request.model_id,
                "model_id": baked_id,
                "geometry_bytes": len(baked_geometry),
                "usdz_published": usdz_url is not None,
            },
        )
        return BakedAssetResponse(
            model_id=baked_id,
            geometry_url=geometry_url,
            usdz_url=usdz_url,
            manifest=manifest,
        )


__all__ = ["MaterialBakeError", "MaterialBakeService"]
