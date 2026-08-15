"""Asynchronous image-to-3D provider integration with an offline GLB fallback."""

import asyncio
import io
import json
import logging
import math
import re
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import httpx
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import Settings
from app.services.adapters.meshy_adapter import (
    MESHY_PROVIDER,
    MeshyAdapter,
)
from app.services.fallback_geometry import build_fallback_sofa_glb


try:
    from gradio_client import Client, handle_file
except ImportError:  # pragma: no cover - exercised on minimal deployments.
    Client = None  # type: ignore
    handle_file = None  # type: ignore

try:
    import trimesh
except ImportError:  # pragma: no cover - accessor parser remains available.
    trimesh = None  # type: ignore


LOGGER = logging.getLogger(__name__)

TRIPO_PROVIDER = "tripo3d"
HUGGINGFACE_PROVIDER = "huggingface"
FALLBACK_PROVIDER = "mock"
FINAL_TRIPO_STATUSES = {
    "failed",
    "banned",
    "expired",
    "cancelled",
    "unknown",
}
FALLBACK_GLB_PATH = (
    Path(__file__).resolve().parent.parent / "fixtures" / "fallback_sofa.glb"
)


@dataclass(frozen=True)
class GeometryGenerationResult:
    """A generated model plus non-secret provider provenance."""

    glb_bytes: bytes
    provider: str
    fallback_used: bool
    source_count: int
    provider_errors: Tuple[str, ...] = ()
    usdz_bytes: Optional[bytes] = None


@dataclass(frozen=True)
class GeometryDimensions:
    """Axis-aligned glTF extents expressed in metres."""

    width_m: float
    height_m: float
    depth_m: float

    def as_dict(self) -> Dict[str, float]:
        return {
            "width_m": self.width_m,
            "height_m": self.height_m,
            "depth_m": self.depth_m,
        }


@dataclass(frozen=True)
class GeometryBounds:
    """Exact glTF-axis scene bounds and the source-unit conversion to metres."""

    minimum: Tuple[float, float, float]
    maximum: Tuple[float, float, float]
    unit_scale_to_m: float

    @property
    def extents(self) -> Tuple[float, float, float]:
        return tuple(
            self.maximum[index] - self.minimum[index]
            for index in range(3)
        )

    @property
    def minimum_m(self) -> Tuple[float, float, float]:
        return tuple(
            value * self.unit_scale_to_m for value in self.minimum
        )

    @property
    def maximum_m(self) -> Tuple[float, float, float]:
        return tuple(
            value * self.unit_scale_to_m for value in self.maximum
        )

    @property
    def extents_m(self) -> Tuple[float, float, float]:
        return tuple(
            value * self.unit_scale_to_m for value in self.extents
        )


class ProviderRequestError(RuntimeError):
    """Internal provider error with safe diagnostic context."""

    def __init__(self, provider: str, message: str) -> None:
        RuntimeError.__init__(self, message)
        self.provider = provider


class GeometryGenerationError(RuntimeError):
    """Raised when no configured provider or fallback can return a valid GLB."""

    def __init__(self, message: str, provider_errors: Optional[List[str]] = None) -> None:
        RuntimeError.__init__(self, message)
        self.provider_errors = tuple(provider_errors or [])


def build_minimal_triangle_glb() -> bytes:
    """Build a minimal valid GLB for isolated structural unit tests."""

    binary_payload = struct.pack(
        "<9f3H",
        -0.5,
        0.0,
        0.0,
        0.5,
        0.0,
        0.0,
        0.0,
        0.75,
        0.0,
        0,
        1,
        2,
    )
    document = {
        "asset": {"generator": "Furniture WebAR offline fallback", "version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "fallback_triangle"}],
        "meshes": [
            {
                "name": "fallback_triangle",
                "primitives": [
                    {
                        "attributes": {"POSITION": 0},
                        "indices": 1,
                        "mode": 4,
                    }
                ],
            }
        ],
        "buffers": [{"byteLength": len(binary_payload)}],
        "bufferViews": [
            {
                "buffer": 0,
                "byteLength": 36,
                "byteOffset": 0,
                "target": 34962,
            },
            {
                "buffer": 0,
                "byteLength": 6,
                "byteOffset": 36,
                "target": 34963,
            },
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": 3,
                "max": [0.5, 0.75, 0.0],
                "min": [-0.5, 0.0, 0.0],
                "type": "VEC3",
            },
            {
                "bufferView": 1,
                "componentType": 5123,
                "count": 3,
                "type": "SCALAR",
            },
        ],
    }
    json_payload = json.dumps(
        document, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    json_payload += b" " * ((4 - len(json_payload) % 4) % 4)
    padded_binary = binary_payload + b"\x00" * (
        (4 - len(binary_payload) % 4) % 4
    )
    json_chunk = struct.pack("<II", len(json_payload), 0x4E4F534A) + json_payload
    binary_chunk = (
        struct.pack("<II", len(padded_binary), 0x004E4942) + padded_binary
    )
    total_length = 12 + len(json_chunk) + len(binary_chunk)
    return (
        b"glTF"
        + struct.pack("<II", 2, total_length)
        + json_chunk
        + binary_chunk
    )


def validate_glb(glb_bytes: bytes, maximum_bytes: Optional[int] = None) -> None:
    """Validate the GLB header and chunk envelope before downstream use."""

    if not isinstance(glb_bytes, bytes):
        raise ValueError("GLB payload must be bytes")
    if len(glb_bytes) < 20:
        raise ValueError("GLB payload is too small")
    if maximum_bytes is not None and len(glb_bytes) > maximum_bytes:
        raise ValueError(
            "GLB payload exceeds maximum size of {0} bytes".format(maximum_bytes)
        )
    if glb_bytes[:4] != b"glTF":
        raise ValueError("GLB magic header is invalid")
    version, declared_length = struct.unpack("<II", glb_bytes[4:12])
    if version != 2:
        raise ValueError("only GLB version 2 is supported")
    if declared_length != len(glb_bytes):
        raise ValueError("GLB declared length does not match payload length")

    offset = 12
    chunk_index = 0
    while offset < declared_length:
        if offset + 8 > declared_length:
            raise ValueError("GLB chunk header is truncated")
        chunk_length, chunk_type = struct.unpack(
            "<II", glb_bytes[offset : offset + 8]
        )
        offset += 8
        if chunk_length % 4 != 0:
            raise ValueError("GLB chunk length must be aligned to four bytes")
        if offset + chunk_length > declared_length:
            raise ValueError("GLB chunk data is truncated")
        if chunk_index == 0 and chunk_type != 0x4E4F534A:
            raise ValueError("first GLB chunk must contain JSON")
        offset += chunk_length
        chunk_index += 1
    if offset != declared_length or chunk_index == 0:
        raise ValueError("GLB chunk envelope is invalid")


def _parse_glb_chunks(glb_bytes: bytes) -> Tuple[Dict[str, Any], bytes]:
    validate_glb(glb_bytes)
    offset = 12
    document = None  # type: Optional[Dict[str, Any]]
    binary_chunk = b""
    while offset < len(glb_bytes):
        chunk_length, chunk_type = struct.unpack_from("<II", glb_bytes, offset)
        chunk_start = offset + 8
        chunk_data = glb_bytes[chunk_start : chunk_start + chunk_length]
        if chunk_type == 0x4E4F534A:
            try:
                parsed = json.loads(
                    chunk_data.rstrip(b" \t\r\n\x00").decode("utf-8")
                )
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("GLB JSON chunk is invalid") from exc
            if not isinstance(parsed, dict):
                raise ValueError("GLB JSON document must be an object")
            document = parsed
        elif chunk_type == 0x004E4942 and not binary_chunk:
            binary_chunk = chunk_data
        offset = chunk_start + chunk_length
    if document is None:
        raise ValueError("GLB has no JSON document")
    return document, binary_chunk


def _node_local_matrix(node: Dict[str, Any]) -> np.ndarray:
    matrix_value = node.get("matrix")
    if isinstance(matrix_value, list) and len(matrix_value) == 16:
        matrix = np.asarray(matrix_value, dtype=np.float64).reshape(
            (4, 4), order="F"
        )
        if np.all(np.isfinite(matrix)):
            return matrix
        raise ValueError("GLB node matrix contains non-finite values")

    translation = np.asarray(
        node.get("translation", [0.0, 0.0, 0.0]), dtype=np.float64
    )
    scale = np.asarray(
        node.get("scale", [1.0, 1.0, 1.0]), dtype=np.float64
    )
    rotation = np.asarray(
        node.get("rotation", [0.0, 0.0, 0.0, 1.0]), dtype=np.float64
    )
    if (
        translation.shape != (3,)
        or scale.shape != (3,)
        or rotation.shape != (4,)
        or not np.all(np.isfinite(translation))
        or not np.all(np.isfinite(scale))
        or not np.all(np.isfinite(rotation))
    ):
        raise ValueError("GLB node transform is invalid")
    quaternion_norm = float(np.linalg.norm(rotation))
    if quaternion_norm <= np.finfo(np.float64).eps:
        raise ValueError("GLB node quaternion has zero length")
    x_value, y_value, z_value, w_value = rotation / quaternion_norm
    rotation_matrix = np.array(
        [
            [
                1.0 - 2.0 * (y_value * y_value + z_value * z_value),
                2.0 * (x_value * y_value - z_value * w_value),
                2.0 * (x_value * z_value + y_value * w_value),
                0.0,
            ],
            [
                2.0 * (x_value * y_value + z_value * w_value),
                1.0 - 2.0 * (x_value * x_value + z_value * z_value),
                2.0 * (y_value * z_value - x_value * w_value),
                0.0,
            ],
            [
                2.0 * (x_value * z_value - y_value * w_value),
                2.0 * (y_value * z_value + x_value * w_value),
                1.0 - 2.0 * (x_value * x_value + y_value * y_value),
                0.0,
            ],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    scale_matrix = np.diag(
        [scale[0], scale[1], scale[2], 1.0]
    ).astype(np.float64)
    translation_matrix = np.eye(4, dtype=np.float64)
    translation_matrix[:3, 3] = translation
    return np.matmul(
        translation_matrix, np.matmul(rotation_matrix, scale_matrix)
    )


def _read_position_accessor(
    document: Dict[str, Any],
    binary_chunk: bytes,
    accessor_index: int,
) -> np.ndarray:
    accessors = document.get("accessors")
    buffer_views = document.get("bufferViews")
    if (
        not isinstance(accessors, list)
        or not isinstance(buffer_views, list)
        or accessor_index < 0
        or accessor_index >= len(accessors)
    ):
        raise ValueError("GLB position accessor is invalid")
    accessor = accessors[accessor_index]
    if (
        not isinstance(accessor, dict)
        or accessor.get("type") != "VEC3"
        or not isinstance(accessor.get("count"), int)
        or accessor["count"] <= 0
    ):
        raise ValueError("GLB POSITION accessor must be a non-empty VEC3")
    view_index = accessor.get("bufferView")
    if (
        not isinstance(view_index, int)
        or view_index < 0
        or view_index >= len(buffer_views)
    ):
        # Accessor extrema are still useful for structural fixtures.
        minimum = accessor.get("min")
        maximum = accessor.get("max")
        if (
            isinstance(minimum, list)
            and isinstance(maximum, list)
            and len(minimum) == 3
            and len(maximum) == 3
        ):
            minimum_array = np.asarray(minimum, dtype=np.float64)
            maximum_array = np.asarray(maximum, dtype=np.float64)
            return np.asarray(
                [
                    [x_value, y_value, z_value]
                    for x_value in (minimum_array[0], maximum_array[0])
                    for y_value in (minimum_array[1], maximum_array[1])
                    for z_value in (minimum_array[2], maximum_array[2])
                ],
                dtype=np.float64,
            )
        raise ValueError("GLB POSITION accessor has no readable bufferView")
    view = buffer_views[view_index]
    if not isinstance(view, dict) or view.get("buffer", 0) != 0:
        raise ValueError("GLB POSITION bufferView must reference GLB buffer 0")
    component_types = {
        5120: np.dtype("<i1"),
        5121: np.dtype("<u1"),
        5122: np.dtype("<i2"),
        5123: np.dtype("<u2"),
        5125: np.dtype("<u4"),
        5126: np.dtype("<f4"),
    }
    component_type = accessor.get("componentType")
    component_dtype = component_types.get(component_type)
    if component_dtype is None:
        raise ValueError("GLB POSITION component type is unsupported")
    component_size = component_dtype.itemsize
    element_size = component_size * 3
    byte_stride = int(view.get("byteStride", element_size))
    if byte_stride < element_size or byte_stride % component_size != 0:
        raise ValueError("GLB POSITION byte stride is invalid")
    byte_offset = int(view.get("byteOffset", 0)) + int(
        accessor.get("byteOffset", 0)
    )
    count = int(accessor["count"])
    final_byte = byte_offset + (count - 1) * byte_stride + element_size
    if byte_offset < 0 or final_byte > len(binary_chunk):
        raise ValueError("GLB POSITION accessor exceeds binary chunk")
    positions = np.ndarray(
        shape=(count, 3),
        dtype=component_dtype,
        buffer=binary_chunk,
        offset=byte_offset,
        strides=(byte_stride, component_size),
    ).astype(np.float64, copy=True)
    if not np.all(np.isfinite(positions)):
        raise ValueError("GLB POSITION accessor contains non-finite values")
    return positions


def extract_glb_bounds(glb_bytes: bytes) -> GeometryBounds:
    """Return exact scene bounds in native glTF X/Y/Z coordinates."""

    validate_glb(glb_bytes)
    document, binary_chunk = _parse_glb_chunks(glb_bytes)
    nodes = document.get("nodes")
    meshes = document.get("meshes")
    if not isinstance(nodes, list) or not isinstance(meshes, list):
        raise ValueError("GLB must contain nodes and meshes")
    scene_index = document.get("scene", 0)
    scenes = document.get("scenes")
    root_indices = []  # type: List[int]
    if (
        isinstance(scenes, list)
        and isinstance(scene_index, int)
        and 0 <= scene_index < len(scenes)
        and isinstance(scenes[scene_index], dict)
    ):
        root_indices = [
            index
            for index in scenes[scene_index].get("nodes", [])
            if isinstance(index, int)
        ]
    if not root_indices:
        child_indices = {
            child
            for node in nodes
            if isinstance(node, dict)
            for child in node.get("children", [])
            if isinstance(child, int)
        }
        root_indices = [
            index for index in range(len(nodes)) if index not in child_indices
        ]

    world_points = []  # type: List[np.ndarray]
    visited_stack = set()

    def visit(node_index: int, parent_matrix: np.ndarray) -> None:
        if node_index < 0 or node_index >= len(nodes):
            raise ValueError("GLB scene references an invalid node")
        # Cycles are forbidden by glTF; catch malformed files explicitly.
        if node_index in visited_stack:
            raise ValueError("GLB node graph contains a cycle")
        node = nodes[node_index]
        if not isinstance(node, dict):
            raise ValueError("GLB node must be an object")
        visited_stack.add(node_index)
        world_matrix = np.matmul(parent_matrix, _node_local_matrix(node))
        mesh_index = node.get("mesh")
        if isinstance(mesh_index, int):
            if mesh_index < 0 or mesh_index >= len(meshes):
                raise ValueError("GLB node references an invalid mesh")
            mesh = meshes[mesh_index]
            primitives = (
                mesh.get("primitives", [])
                if isinstance(mesh, dict)
                else []
            )
            for primitive in primitives:
                attributes = (
                    primitive.get("attributes", {})
                    if isinstance(primitive, dict)
                    else {}
                )
                position_index = attributes.get("POSITION")
                if not isinstance(position_index, int):
                    continue
                positions = _read_position_accessor(
                    document, binary_chunk, position_index
                )
                homogeneous = np.concatenate(
                    (
                        positions,
                        np.ones((positions.shape[0], 1), dtype=np.float64),
                    ),
                    axis=1,
                )
                transformed = np.matmul(
                    world_matrix, homogeneous.T
                ).T
                world_points.append(transformed[:, :3])
        for child_index in node.get("children", []):
            if isinstance(child_index, int):
                visit(child_index, world_matrix)
        visited_stack.remove(node_index)

    for root_index in root_indices:
        visit(root_index, np.eye(4, dtype=np.float64))
    if not world_points:
        raise ValueError("GLB contains no POSITION geometry")
    points = np.concatenate(world_points, axis=0)
    minimum = np.min(points, axis=0)
    maximum = np.max(points, axis=0)
    extents = maximum - minimum
    if not np.all(np.isfinite(extents)) or np.any(extents < 0.0):
        raise ValueError("GLB geometry has invalid physical extents")
    asset = document.get("asset", {})
    extras = asset.get("extras", {}) if isinstance(asset, dict) else {}
    unit_name = str(extras.get("units", "meters")).strip().lower()
    unit_scale = {
        "m": 1.0,
        "meter": 1.0,
        "meters": 1.0,
        "cm": 0.01,
        "centimeter": 0.01,
        "centimeters": 0.01,
        "mm": 0.001,
        "millimeter": 0.001,
        "millimeters": 0.001,
    }.get(unit_name, 1.0)
    return GeometryBounds(
        minimum=tuple(float(value) for value in minimum),
        maximum=tuple(float(value) for value in maximum),
        unit_scale_to_m=unit_scale,
    )


def _extract_dimensions_from_accessors(glb_bytes: bytes) -> GeometryDimensions:
    bounds = extract_glb_bounds(glb_bytes)
    # Legacy planar fixtures have one zero axis. Keep their dimension contract
    # usable without misrepresenting a negative or non-finite extent.
    extents_m = np.maximum(
        np.asarray(bounds.extents_m, dtype=np.float64), 1.0e-6
    )
    return GeometryDimensions(
        width_m=round(float(extents_m[0]), 6),
        height_m=round(float(extents_m[1]), 6),
        depth_m=round(float(extents_m[2]), 6),
    )


def extract_glb_dimensions(glb_bytes: bytes) -> GeometryDimensions:
    """Calculate exact scene extents, preferring trimesh when installed."""

    validate_glb(glb_bytes)
    accessor_dimensions = _extract_dimensions_from_accessors(glb_bytes)
    if trimesh is not None:
        try:
            loaded = trimesh.load(
                file_obj=io.BytesIO(glb_bytes),
                file_type="glb",
                force="scene",
                process=False,
            )
            bounds = np.asarray(loaded.bounds, dtype=np.float64)
            if bounds.shape == (2, 3):
                extents = bounds[1] - bounds[0]
                if np.all(np.isfinite(extents)) and np.all(extents > 0.0):
                    # trimesh commonly converts glTF Y-up scenes to Z-up.
                    candidates = (
                        GeometryDimensions(
                            width_m=round(float(extents[0]), 6),
                            height_m=round(float(extents[1]), 6),
                            depth_m=round(float(extents[2]), 6),
                        ),
                        GeometryDimensions(
                            width_m=round(float(extents[0]), 6),
                            height_m=round(float(extents[2]), 6),
                            depth_m=round(float(extents[1]), 6),
                        ),
                    )
                    reference = np.asarray(
                        [
                            accessor_dimensions.width_m,
                            accessor_dimensions.height_m,
                            accessor_dimensions.depth_m,
                        ]
                    )
                    selected = min(
                        candidates,
                        key=lambda item: float(
                            np.linalg.norm(
                                np.asarray(
                                    [
                                        item.width_m,
                                        item.height_m,
                                        item.depth_m,
                                    ]
                                )
                                - reference
                            )
                        ),
                    )
                    if np.allclose(
                        np.asarray(
                            [
                                selected.width_m,
                                selected.height_m,
                                selected.depth_m,
                            ]
                        ),
                        reference,
                        rtol=1.0e-4,
                        atol=1.0e-6,
                    ):
                        return selected
        except Exception as exc:
            LOGGER.warning(
                "trimesh extent extraction failed; using GLB accessor parser",
                extra={
                    "event": "trimesh_extent_fallback",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc)[:300],
                },
            )
    return accessor_dimensions


def apply_uniform_scale_to_glb(
    glb_bytes: bytes, scale_factor: float
) -> bytes:
    """Apply a uniform root transform while preserving every GLB data chunk."""

    try:
        normalized_scale = float(scale_factor)
    except (TypeError, ValueError) as exc:
        raise ValueError("scale_factor must be a positive finite number") from exc
    if (
        not math.isfinite(normalized_scale)
        or normalized_scale <= 0.0
        or normalized_scale < 1.0e-6
        or normalized_scale > 1.0e6
    ):
        raise ValueError("scale_factor is outside safe uniform scale bounds")
    document, _ = _parse_glb_chunks(glb_bytes)
    nodes = document.get("nodes")
    scenes = document.get("scenes")
    scene_index = document.get("scene", 0)
    if not isinstance(nodes, list):
        raise ValueError("GLB has no node list")
    root_indices = []  # type: List[int]
    if (
        isinstance(scenes, list)
        and isinstance(scene_index, int)
        and 0 <= scene_index < len(scenes)
        and isinstance(scenes[scene_index], dict)
    ):
        root_indices = [
            item
            for item in scenes[scene_index].get("nodes", [])
            if isinstance(item, int)
        ]
    if not root_indices:
        child_indices = {
            child
            for node in nodes
            if isinstance(node, dict)
            for child in node.get("children", [])
            if isinstance(child, int)
        }
        root_indices = [
            index for index in range(len(nodes)) if index not in child_indices
        ]
    uniform_matrix = np.diag(
        [normalized_scale, normalized_scale, normalized_scale, 1.0]
    )
    for node_index in root_indices:
        if node_index < 0 or node_index >= len(nodes):
            raise ValueError("GLB scene references an invalid root node")
        node = nodes[node_index]
        if not isinstance(node, dict):
            raise ValueError("GLB root node must be an object")
        if isinstance(node.get("matrix"), list):
            scaled_matrix = np.matmul(
                uniform_matrix, _node_local_matrix(node)
            )
            node["matrix"] = scaled_matrix.reshape(16, order="F").tolist()
        else:
            translation = node.get("translation", [0.0, 0.0, 0.0])
            scale = node.get("scale", [1.0, 1.0, 1.0])
            if not (
                isinstance(translation, list)
                and len(translation) == 3
                and isinstance(scale, list)
                and len(scale) == 3
            ):
                raise ValueError("GLB root TRS transform is invalid")
            node["translation"] = [
                float(value) * normalized_scale for value in translation
            ]
            node["scale"] = [
                float(value) * normalized_scale for value in scale
            ]

    asset = document.get("asset")
    if isinstance(asset, dict):
        extras = asset.setdefault("extras", {})
        if isinstance(extras, dict):
            extras["units"] = "meters"
            extras["applied_uniform_scale"] = normalized_scale

    original_json_length, original_json_type = struct.unpack_from(
        "<II", glb_bytes, 12
    )
    if original_json_type != 0x4E4F534A:
        raise ValueError("GLB first chunk is not JSON")
    remaining_chunks = glb_bytes[20 + original_json_length :]
    json_payload = json.dumps(
        document, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    json_payload += b" " * ((4 - len(json_payload) % 4) % 4)
    json_chunk = (
        struct.pack("<II", len(json_payload), 0x4E4F534A)
        + json_payload
    )
    total_length = 12 + len(json_chunk) + len(remaining_chunks)
    scaled_glb = (
        b"glTF"
        + struct.pack("<II", 2, total_length)
        + json_chunk
        + remaining_chunks
    )
    validate_glb(scaled_glb)
    return scaled_glb


class GeometryGenerator:
    """Generate GLB geometry through Tripo3D, Hugging Face, or local fallback."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        gradio_client_factory: Optional[Any] = None,
        gradio_file_handler: Optional[Any] = None,
        meshy_adapter: Optional[Any] = None,
    ) -> None:
        self.settings = settings or Settings()
        self._gradio_client_factory = (
            gradio_client_factory
            if gradio_client_factory is not None
            else Client
        )
        self._gradio_file_handler = (
            gradio_file_handler
            if gradio_file_handler is not None
            else handle_file
        )
        self._meshy_adapter = meshy_adapter
        self.tripo_proxy_url = self.settings.TRIPO_PROXY_URL
        self._owns_http_client = http_client is None
        if http_client is None:
            timeout = httpx.Timeout(
                connect=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
                read=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
                write=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
                pool=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
            )
            self._http_client = httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=True,
                limits=httpx.Limits(
                    max_connections=20,
                    max_keepalive_connections=10,
                ),
                headers={"User-Agent": "Furniture-WebAR-Geometry/1.0"},
                proxy=self.tripo_proxy_url,
            )
        else:
            self._http_client = http_client

    async def aclose(self) -> None:
        """Close the internally owned HTTP connection pool."""

        if self._owns_http_client:
            await self._http_client.aclose()

    @staticmethod
    def _secret_value(secret: Any) -> Optional[str]:
        if secret is None:
            return None
        if hasattr(secret, "get_secret_value"):
            value = str(secret.get_secret_value()).strip()
        else:
            value = str(secret).strip()
        return value or None

    @staticmethod
    def _detect_image_type(image_bytes: bytes) -> Tuple[str, str]:
        if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            return "png", "image/png"
        if image_bytes.startswith(b"\xff\xd8\xff"):
            return "jpg", "image/jpeg"
        if (
            len(image_bytes) >= 12
            and image_bytes[:4] == b"RIFF"
            and image_bytes[8:12] == b"WEBP"
        ):
            return "webp", "image/webp"
        raise ValueError("image_bytes must contain a PNG, JPEG, or WebP image")

    def _compose_multiview_image(
        self, source_images: Sequence[bytes]
    ) -> bytes:
        """Build a deterministic square view atlas for single-image Spaces.

        Providers with native multiview contracts can be added independently;
        the atlas keeps current TripoSR/SF3D Spaces useful and ensures the
        complete set of submitted viewpoints influences the request.
        """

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
        opened_images = []  # type: List[Image.Image]
        try:
            for image_bytes in source_images:
                if not isinstance(image_bytes, bytes) or not image_bytes:
                    raise ValueError(
                        "each source image must be non-empty bytes"
                    )
                self._detect_image_type(image_bytes)
                with Image.open(io.BytesIO(image_bytes)) as opened:
                    opened.load()
                    oriented = ImageOps.exif_transpose(opened)
                    opened_images.append(oriented.convert("RGB"))
            columns = int(math.ceil(math.sqrt(len(opened_images))))
            rows = int(math.ceil(len(opened_images) / float(columns)))
            tile_size = max(
                256,
                min(
                    768,
                    int(
                        1536
                        / float(max(columns, rows))
                    ),
                ),
            )
            canvas = Image.new(
                "RGB",
                (columns * tile_size, rows * tile_size),
                (245, 245, 245),
            )
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            for index, source in enumerate(opened_images):
                thumbnail = source.copy()
                thumbnail.thumbnail(
                    (tile_size - 16, tile_size - 16), resampling
                )
                x_offset = (
                    (index % columns) * tile_size
                    + (tile_size - thumbnail.width) // 2
                )
                y_offset = (
                    (index // columns) * tile_size
                    + (tile_size - thumbnail.height) // 2
                )
                canvas.paste(thumbnail, (x_offset, y_offset))
                thumbnail.close()
            output = io.BytesIO()
            canvas.save(output, format="JPEG", quality=94, optimize=True)
            canvas.close()
            return output.getvalue()
        except (
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            UnidentifiedImageError,
            OSError,
        ) as exc:
            raise ValueError(
                "source_images must contain valid PNG, JPEG, or WebP images"
            ) from exc
        finally:
            for opened_image in opened_images:
                opened_image.close()

    @staticmethod
    def _safe_provider_message(response: httpx.Response) -> str:
        """Extract useful, credential-free detail from provider errors.

        Tripo commonly returns an HTTP 2xx response with a non-zero ``code``
        for a malformed task.  The old implementation only logged that code,
        which made a live OAT failure indistinguishable from an invalid key.
        Parse JSON regardless of the advertised content type and include the
        provider message/request id while keeping the result bounded.
        """

        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            data = payload.get("data")
            data_dict = data if isinstance(data, dict) else {}
            message = (
                payload.get("message")
                or payload.get("error")
                or payload.get("detail")
                or payload.get("msg")
                or payload.get("error_msg")
                or payload.get("suggestion")
                or data_dict.get("message")
                or data_dict.get("error")
                or data_dict.get("error_msg")
            )
            code = payload.get("code")
            request_id = (
                payload.get("request_id")
                or payload.get("requestId")
                or response.headers.get("x-request-id")
                or response.headers.get("x-tripo-trace-id")
            )
            parts = []  # type: List[str]
            if code is not None:
                parts.append("code={0}".format(code))
            if message:
                parts.append(str(message)[:300])
            if request_id:
                parts.append("request_id={0}".format(str(request_id)[:120]))
            if parts:
                return "; ".join(parts)[:500]
        body = response.text.strip()
        if body:
            return body[:300]
        return response.reason_phrase[:100] or "provider request failed"

    async def _request_json(
        self,
        provider: str,
        method: str,
        url: str,
        retry_transient: Optional[bool] = None,
        **kwargs: Any
    ) -> Dict[str, Any]:
        normalized_method = method.strip().upper()
        allow_transient_retry = (
            normalized_method in ("GET", "HEAD", "OPTIONS")
            if retry_transient is None
            else retry_transient
        )
        maximum_attempts = self.settings.TRIPO3D_MAX_ATTEMPTS
        response = None  # type: Optional[httpx.Response]
        for attempt in range(1, maximum_attempts + 1):
            try:
                response = await self._http_client.request(
                    normalized_method, url, **kwargs
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if allow_transient_retry and attempt < maximum_attempts:
                    await self._wait_before_provider_retry(
                        provider=provider,
                        attempt=attempt,
                        reason=type(exc).__name__,
                    )
                    continue
                if isinstance(exc, httpx.TimeoutException):
                    raise ProviderRequestError(
                        provider, "request timed out"
                    ) from exc
                raise ProviderRequestError(
                    provider,
                    "HTTP transport failed: {0}".format(type(exc).__name__),
                ) from exc

            retryable_status = response.status_code == 429 or (
                allow_transient_retry
                and response.status_code in (408, 425, 500, 502, 503, 504)
            )
            if (
                not response.is_success
                and retryable_status
                and attempt < maximum_attempts
            ):
                await self._wait_before_provider_retry(
                    provider=provider,
                    attempt=attempt,
                    reason="HTTP {0}".format(response.status_code),
                    retry_after=response.headers.get("Retry-After"),
                )
                continue
            break

        if response is None:
            raise ProviderRequestError(
                provider, "provider request failed without a response"
            )
        if not response.is_success:
            raise ProviderRequestError(
                provider,
                "provider returned HTTP {0}: {1}".format(
                    response.status_code, self._safe_provider_message(response)
                ),
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderRequestError(
                provider, "provider returned invalid JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderRequestError(provider, "provider JSON must be an object")
        if provider == TRIPO_PROVIDER and payload.get("code", 0) != 0:
            # Surface the API's actual validation message (for example an
            # unsupported P1 parameter) in structured logs.  Do not expose
            # the request body or Authorization header.
            try:
                response_message = self._safe_provider_message(response)
            except Exception:
                response_message = "provider returned a non-zero API code"
            raise ProviderRequestError(
                provider,
                "provider returned API error: {0}".format(response_message),
            )
        return payload

    async def _wait_before_provider_retry(
        self,
        provider: str,
        attempt: int,
        reason: str,
        retry_after: Optional[str] = None,
    ) -> None:
        delay = self.settings.TRIPO3D_RETRY_BASE_SECONDS * (
            2.0 ** max(0, attempt - 1)
        )
        if retry_after:
            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                pass
        delay = min(delay, 30.0)
        LOGGER.warning(
            "Transient provider request failure; retrying",
            extra={
                "event": "geometry_provider_retry",
                "provider": provider,
                "attempt": attempt,
                "next_attempt": attempt + 1,
                "reason": reason,
                "delay_seconds": delay,
            },
        )
        await asyncio.sleep(delay)

    @staticmethod
    def _require_data_string(
        provider: str, payload: Dict[str, Any], field_name: str
    ) -> str:
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ProviderRequestError(provider, "response is missing data object")
        value = data.get(field_name)
        if not isinstance(value, str) or not value.strip():
            raise ProviderRequestError(
                provider, "response is missing {0}".format(field_name)
            )
        return value.strip()

    async def _download_glb(self, provider: str, url: str) -> bytes:
        parsed_url = urlparse(url)
        if parsed_url.scheme not in ("https", "http") or not parsed_url.netloc:
            raise ProviderRequestError(provider, "provider returned an invalid model URL")
        response = None  # type: Optional[httpx.Response]
        maximum_attempts = self.settings.TRIPO3D_MAX_ATTEMPTS
        for attempt in range(1, maximum_attempts + 1):
            try:
                response = await self._http_client.get(url)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < maximum_attempts:
                    await self._wait_before_provider_retry(
                        provider=provider,
                        attempt=attempt,
                        reason=type(exc).__name__,
                    )
                    continue
                if isinstance(exc, httpx.TimeoutException):
                    raise ProviderRequestError(
                        provider, "model download timed out"
                    ) from exc
                raise ProviderRequestError(
                    provider,
                    "model download transport failed: {0}".format(
                        type(exc).__name__
                    ),
                ) from exc
            if (
                response.status_code in (408, 425, 429, 500, 502, 503, 504)
                and attempt < maximum_attempts
            ):
                await self._wait_before_provider_retry(
                    provider=provider,
                    attempt=attempt,
                    reason="HTTP {0}".format(response.status_code),
                    retry_after=response.headers.get("Retry-After"),
                )
                continue
            break
        if response is None:
            raise ProviderRequestError(
                provider, "model download failed without a response"
            )
        if not response.is_success:
            raise ProviderRequestError(
                provider,
                "model download returned HTTP {0}".format(response.status_code),
            )
        model_bytes = bytes(response.content)
        try:
            validate_glb(model_bytes, self.settings.MAX_GENERATED_GLB_BYTES)
        except ValueError as exc:
            raise ProviderRequestError(
                provider, "downloaded model is not a valid GLB: {0}".format(exc)
            ) from exc
        return model_bytes

    async def _upload_tripo_image(
        self,
        image_bytes: bytes,
        headers: Dict[str, str],
    ) -> Tuple[str, str]:
        image_type, media_type = self._detect_image_type(image_bytes)
        upload_payload = await self._request_json(
            TRIPO_PROVIDER,
            "POST",
            "{0}/upload/sts".format(self.settings.TRIPO3D_BASE_URL),
            headers=headers,
            files={"file": ("source.{0}".format(image_type), image_bytes, media_type)},
            retry_transient=True,
        )
        image_token = self._require_data_string(
            TRIPO_PROVIDER, upload_payload, "image_token"
        )
        return image_type, image_token

    async def _generate_with_tripo_images(
        self,
        source_images: Sequence[bytes],
        api_key: str,
    ) -> bytes:
        """Generate through Tripo's native single- or multiview contract.

        Native multiview input is positional and must be supplied as
        ``front, left, back, right``. Tripo requires a four-slot ``files``
        array; missing optional views are represented by empty objects.
        """

        if not source_images:
            raise ValueError("source_images must not be empty")
        if len(source_images) > 4:
            LOGGER.warning(
                "Tripo received more than four views; using the first four "
                "in the declared front/left/back/right order",
                extra={
                    "event": "tripo_view_count_bounded",
                    "received_views": len(source_images),
                },
            )
            source_images = source_images[:4]
        headers = {"Authorization": "Bearer {0}".format(api_key)}
        uploaded_files = []  # type: List[Dict[str, str]]
        for image_bytes in source_images:
            image_type, image_token = await self._upload_tripo_image(
                image_bytes, headers
            )
            uploaded_files.append(
                {
                    "type": image_type,
                    "file_token": image_token,
                }
            )

        texture_enabled = bool(
            self.settings.TRIPO3D_TEXTURE_ENABLED
            or self.settings.TRIPO3D_PBR_ENABLED
        )
        task_request = {
            "model_version": self.settings.TRIPO3D_MODEL_VERSION,
            # P1 is explicitly capped at 20k faces by Tripo. Clamp a stale
            # production env value instead of turning the whole job into a
            # provider fallback; v3.x can use the configured larger budget.
            "face_limit": (
                min(self.settings.TRIPO3D_FACE_LIMIT, 20_000)
                if self.settings.TRIPO3D_MODEL_VERSION.upper().startswith("P1-")
                else self.settings.TRIPO3D_FACE_LIMIT
            ),
            "texture": texture_enabled,
            "pbr": self.settings.TRIPO3D_PBR_ENABLED,
            "enable_image_autofix": bool(
                self.settings.TRIPO3D_ENABLE_IMAGE_AUTOFIX
            ),
            "auto_size": bool(self.settings.TRIPO3D_AUTO_SIZE),
        }  # type: Dict[str, Any]
        model_version = self.settings.TRIPO3D_MODEL_VERSION.lower()
        if texture_enabled:
            # Both parameters are supported by P1 and v2+ image generation.
            # Geometry alignment reduces projection smearing between the four
            # furniture views, while align_image gives Blender a consistently
            # oriented source mesh for zoning and metric calibration.
            task_request["texture_alignment"] = (
                self.settings.TRIPO3D_TEXTURE_ALIGNMENT
            )
            task_request["orientation"] = self.settings.TRIPO3D_ORIENTATION
        # The current P1 contract supports standard, detailed and extreme
        # texture tiers. This used to be v3-only, so keep the version guard
        # explicit to avoid sending it to historical provider models.
        if texture_enabled and model_version.startswith(
            ("p1-", "v3.0-", "v3.1-")
        ):
            task_request["texture_quality"] = (
                self.settings.TRIPO3D_TEXTURE_QUALITY
            )
        if model_version.startswith(("v3.0-", "v3.1-")):
            geometry_quality = self.settings.TRIPO3D_GEOMETRY_QUALITY.strip().lower()
            if geometry_quality in ("standard", "detailed"):
                task_request["geometry_quality"] = geometry_quality
        if len(uploaded_files) == 1:
            task_request.update(
                {
                    "type": "image_to_model",
                    "file": uploaded_files[0],
                }
            )
        else:
            files = list(uploaded_files)
            files.extend({} for _ in range(4 - len(files)))
            task_request.update(
                {
                    "type": "multiview_to_model",
                    "files": files,
                }
            )

        task_payload = await self._request_json(
            TRIPO_PROVIDER,
            "POST",
            "{0}/task".format(self.settings.TRIPO3D_BASE_URL),
            headers=headers,
            retry_transient=False,
            json=task_request,
        )
        task_id = self._require_data_string(
            TRIPO_PROVIDER, task_payload, "task_id"
        )
        deadline = (
            asyncio.get_running_loop().time()
            + self.settings.TRIPO3D_MAX_POLL_SECONDS
        )

        while True:
            poll_payload = await self._request_json(
                TRIPO_PROVIDER,
                "GET",
                "{0}/task/{1}".format(
                    self.settings.TRIPO3D_BASE_URL, task_id
                ),
                headers=headers,
            )
            data = poll_payload.get("data")
            if not isinstance(data, dict):
                raise ProviderRequestError(
                    TRIPO_PROVIDER, "task response is missing data object"
                )
            status = str(data.get("status", "")).strip().lower()
            if status == "success":
                output = data.get("output")
                if not isinstance(output, dict):
                    raise ProviderRequestError(
                        TRIPO_PROVIDER, "successful task is missing output"
                    )
                if self.settings.TRIPO3D_PBR_ENABLED:
                    model_url = output.get("pbr_model") or output.get("model")
                else:
                    model_url = output.get("model") or output.get("pbr_model")
                if not isinstance(model_url, str) or not model_url.strip():
                    raise ProviderRequestError(
                        TRIPO_PROVIDER, "successful task has no model URL"
                    )
                return await self._download_glb(
                    TRIPO_PROVIDER, model_url.strip()
                )
            if status in FINAL_TRIPO_STATUSES:
                failure_detail = (
                    data.get("message")
                    or data.get("error")
                    or data.get("reason")
                    or data.get("error_message")
                    or data.get("error_msg")
                    or data.get("status_detail")
                )
                failure_code = data.get("error_code")
                detail = "generation task ended with status {0}".format(
                    status
                )
                if failure_code is not None:
                    detail = "{0} (error_code={1})".format(
                        detail, failure_code
                    )
                if failure_detail:
                    detail = "{0}: {1}".format(
                        detail, str(failure_detail)[:300]
                    )
                raise ProviderRequestError(
                    TRIPO_PROVIDER,
                    detail,
                )
            if status not in ("queued", "running"):
                raise ProviderRequestError(
                    TRIPO_PROVIDER,
                    "generation task returned unsupported status {0}".format(
                        status or "<empty>"
                    ),
                )

            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0.0:
                raise ProviderRequestError(
                    TRIPO_PROVIDER, "generation task polling timed out"
                )
            await asyncio.sleep(
                min(self.settings.TRIPO3D_POLL_INTERVAL_SECONDS, remaining)
            )

    async def _generate_with_tripo(
        self, image_bytes: bytes, api_key: str
    ) -> bytes:
        """Backward-compatible Tripo single-image adapter."""

        return await self._generate_with_tripo_images([image_bytes], api_key)

    @classmethod
    def _gradio_result_candidates(cls, result: Any) -> List[Any]:
        candidates = []  # type: List[Any]
        seen_ids = set()

        def visit(value: Any) -> None:
            value_id = id(value)
            if value_id in seen_ids:
                return
            seen_ids.add(value_id)
            if isinstance(value, bytes):
                candidates.append(value)
                return
            if isinstance(value, (str, Path)):
                candidates.append(value)
                return
            if isinstance(value, dict):
                for key in (
                    "path",
                    "name",
                    "file",
                    "model",
                    "value",
                    "data",
                ):
                    if key in value:
                        visit(value[key])
                for nested_value in value.values():
                    visit(nested_value)
                return
            if isinstance(value, (list, tuple)):
                for nested_value in value:
                    visit(nested_value)
                return
            path_value = getattr(value, "path", None)
            if path_value is not None:
                visit(path_value)

        visit(result)
        candidates.sort(
            key=lambda candidate: 0
            if isinstance(candidate, (str, Path))
            and str(candidate).lower().endswith(".glb")
            else 1
        )
        return candidates

    def _download_gradio_glb_sync(
        self, url: str, api_token: Optional[str]
    ) -> bytes:
        parsed_url = urlparse(url)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            raise ProviderRequestError(
                HUGGINGFACE_PROVIDER, "Gradio artifact URL is invalid"
            )
        headers = {}  # type: Dict[str, str]
        hostname = (parsed_url.hostname or "").lower()
        if api_token and (
            hostname == "huggingface.co"
            or hostname.endswith(".huggingface.co")
            or hostname.endswith(".hf.space")
        ):
            headers["Authorization"] = "Bearer {0}".format(api_token)
        timeout = httpx.Timeout(
            connect=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
            read=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
            write=self.settings.HTTP_REQUEST_TIMEOUT_SECONDS,
            pool=self.settings.HTTP_CONNECT_TIMEOUT_SECONDS,
        )
        try:
            with httpx.Client(
                timeout=timeout,
                follow_redirects=True,
                headers=headers,
            ) as client:
                with client.stream("GET", url) as response:
                    if not response.is_success:
                        raise ProviderRequestError(
                            HUGGINGFACE_PROVIDER,
                            "Gradio artifact download returned HTTP {0}".format(
                                response.status_code
                            ),
                        )
                    chunks = []
                    total_bytes = 0
                    for chunk in response.iter_bytes():
                        total_bytes += len(chunk)
                        if total_bytes > self.settings.MAX_GENERATED_GLB_BYTES:
                            raise ProviderRequestError(
                                HUGGINGFACE_PROVIDER,
                                "Gradio artifact exceeds configured GLB limit",
                            )
                        chunks.append(chunk)
        except ProviderRequestError:
            raise
        except httpx.HTTPError as exc:
            raise ProviderRequestError(
                HUGGINGFACE_PROVIDER,
                "Gradio artifact download failed: {0}".format(
                    type(exc).__name__
                ),
            ) from exc
        model_bytes = b"".join(chunks)
        try:
            validate_glb(model_bytes, self.settings.MAX_GENERATED_GLB_BYTES)
        except ValueError as exc:
            raise ProviderRequestError(
                HUGGINGFACE_PROVIDER,
                "Gradio artifact URL did not return a valid GLB",
            ) from exc
        return model_bytes

    def _extract_gradio_glb(
        self, result: Any, api_token: Optional[str] = None
    ) -> bytes:
        candidate_errors = []  # type: List[str]
        for candidate in self._gradio_result_candidates(result):
            if isinstance(candidate, bytes):
                model_bytes = candidate
                candidate_name = "in-memory result"
            else:
                candidate_text = str(candidate).strip()
                parsed_candidate = urlparse(candidate_text)
                if parsed_candidate.scheme in ("http", "https"):
                    try:
                        return self._download_gradio_glb_sync(
                            candidate_text, api_token
                        )
                    except ProviderRequestError as exc:
                        candidate_errors.append(str(exc))
                        continue
                candidate_path = Path(candidate_text).expanduser()
                if not candidate_path.is_file():
                    candidate_errors.append("result path does not exist")
                    continue
                try:
                    file_size = candidate_path.stat().st_size
                    if file_size > self.settings.MAX_GENERATED_GLB_BYTES:
                        candidate_errors.append(
                            "result exceeds configured GLB limit"
                        )
                        continue
                    model_bytes = candidate_path.read_bytes()
                    candidate_name = candidate_path.name
                except OSError as exc:
                    candidate_errors.append(
                        "result file read failed: {0}".format(
                            type(exc).__name__
                        )
                    )
                    continue
            try:
                validate_glb(
                    model_bytes, self.settings.MAX_GENERATED_GLB_BYTES
                )
            except ValueError as exc:
                candidate_errors.append(
                    "{0} is not valid GLB: {1}".format(
                        candidate_name, exc
                    )
                )
                continue
            return model_bytes
        raise ProviderRequestError(
            HUGGINGFACE_PROVIDER,
            "Gradio Space returned no valid GLB artifact: {0}".format(
                "; ".join(candidate_errors) or "no file result"
            ),
        )

    @staticmethod
    def _sanitize_provider_exception(exc: Exception) -> str:
        """Return useful provider detail without leaking credentials."""

        message = str(exc).strip() or type(exc).__name__
        message = re.sub(
            r"hf_[A-Za-z0-9_-]+",
            "[redacted-hf-token]",
            message,
        )
        message = re.sub(
            r"tsk_[A-Za-z0-9_-]+",
            "[redacted-tripo-key]",
            message,
        )
        message = re.sub(
            r"(?i)(authorization|bearer|token)([=: ]+)[^\s,;]+",
            r"\1\2[redacted]",
            message,
        )
        return message.replace("\r", " ").replace("\n", " ")[:600]

    def _inspect_gradio_api(
        self, client: Any
    ) -> Tuple[str, List[Dict[str, Any]]]:
        configured = self.settings.HUGGINGFACE_GRADIO_API_NAME
        view_api = getattr(client, "view_api", None)
        if not callable(view_api):
            return configured, []

        try:
            api_description = view_api(
                print_info=False,
                return_format="dict",
            )
            named_endpoints = (
                api_description.get("named_endpoints", {})
                if isinstance(api_description, dict)
                else {}
            )
            available = sorted(
                str(endpoint)
                for endpoint in named_endpoints.keys()
                if isinstance(endpoint, str)
            )
        except Exception as exc:
            LOGGER.exception(
                "Hugging Face endpoint discovery failed; space=%s "
                "configured_endpoint=%s error_type=%s error=%s",
                self.settings.HUGGINGFACE_SPACE_ID,
                configured,
                type(exc).__name__,
                self._sanitize_provider_exception(exc),
                extra={
                    "event": "huggingface_endpoint_discovery_failed",
                    "space_id": self.settings.HUGGINGFACE_SPACE_ID,
                    "configured_endpoint": configured,
                    "error_type": type(exc).__name__,
                    "error_message": self._sanitize_provider_exception(exc),
                },
            )
            return configured, []

        if configured in available:
            selected = configured
        else:
            selected = next(
                (
                    candidate
                    for candidate in (
                        "/run_button",
                        "/generate",
                        "/predict",
                    )
                    if candidate in available
                ),
                configured,
            )
        endpoint_description = named_endpoints.get(selected, {})
        parameters = (
            endpoint_description.get("parameters", [])
            if isinstance(endpoint_description, dict)
            else []
        )
        parameter_specs = [
            item for item in parameters if isinstance(item, dict)
        ]
        LOGGER.info(
            "Resolved Hugging Face endpoint; space=%s configured=%s "
            "selected=%s available=%s parameter_count=%s",
            self.settings.HUGGINGFACE_SPACE_ID,
            configured,
            selected,
            ",".join(available),
            len(parameter_specs),
            extra={
                "event": "huggingface_endpoint_resolved",
                "space_id": self.settings.HUGGINGFACE_SPACE_ID,
                "configured_endpoint": configured,
                "selected_endpoint": selected,
                "available_endpoints": available,
                "parameter_count": len(parameter_specs),
            },
        )
        return selected, parameter_specs

    def _resolve_gradio_api_name(self, client: Any) -> str:
        """Backward-compatible endpoint-only adapter used by older callers."""

        return self._inspect_gradio_api(client)[0]

    @staticmethod
    def _gradio_parameter_value(
        parameter: Dict[str, Any], uploaded_file: Any
    ) -> Any:
        identity = " ".join(
            str(parameter.get(key, ""))
            for key in ("parameter_name", "label", "component")
        ).strip().lower()
        normalized = re.sub(r"[^a-z0-9]+", "_", identity).strip("_")
        if any(
            marker in normalized
            for marker in (
                "image",
                "input_img",
                "input_file",
                "foreground_image",
            )
        ):
            return uploaded_file
        if "foreground" in normalized and "ratio" in normalized:
            return 0.85
        if "texture" in normalized and "resolution" in normalized:
            return 1024
        if "remesh" in normalized:
            return "None"
        if "vertex" in normalized and (
            "count" in normalized or "number" in normalized
        ):
            return -1
        if "mc_resolution" in normalized or (
            "marching" in normalized and "resolution" in normalized
        ):
            return 256
        if "remove" in normalized and "background" in normalized:
            return True
        if "seed" in normalized:
            return 0
        if "default" in parameter:
            return parameter["default"]
        example_input = parameter.get("example_input")
        if example_input is not None:
            return example_input
        raise ProviderRequestError(
            HUGGINGFACE_PROVIDER,
            "unsupported required Gradio parameter: {0}".format(
                parameter.get("parameter_name")
                or parameter.get("label")
                or "<unnamed>"
            ),
        )

    @classmethod
    def _predict_gradio(
        cls,
        client: Any,
        uploaded_file: Any,
        api_name: str,
        parameter_specs: Optional[List[Dict[str, Any]]] = None,
    ) -> Any:
        if parameter_specs:
            arguments = [
                cls._gradio_parameter_value(parameter, uploaded_file)
                for parameter in parameter_specs
            ]
            return client.predict(*arguments, api_name=api_name)
        if api_name == "/run_button":
            return client.predict(
                uploaded_file,
                0.85,
                "None",
                -1,
                1024,
                api_name=api_name,
            )
        return client.predict(uploaded_file, api_name=api_name)

    def _generate_with_huggingface_sync(
        self, image_bytes: bytes, api_token: str, space_id: str
    ) -> bytes:
        if (
            self._gradio_client_factory is None
            or self._gradio_file_handler is None
        ):
            raise ProviderRequestError(
                HUGGINGFACE_PROVIDER,
                "gradio_client is not installed",
            )
        image_extension, _ = self._detect_image_type(image_bytes)
        with tempfile.TemporaryDirectory(
            prefix="webar-hf-gradio-"
        ) as temporary_directory:
            temporary_path = Path(temporary_directory)
            input_path = temporary_path / "source.{0}".format(
                image_extension
            )
            download_directory = temporary_path / "downloads"
            input_path.write_bytes(image_bytes)
            try:
                client = self._gradio_client_factory(
                    space_id,
                    hf_token=api_token,
                    verbose=False,
                    download_files=str(download_directory),
                )
                api_name, parameter_specs = self._inspect_gradio_api(client)
                result = self._predict_gradio(
                    client,
                    self._gradio_file_handler(str(input_path)),
                    api_name,
                    parameter_specs,
                )
            except ProviderRequestError:
                raise
            except Exception as exc:
                raise ProviderRequestError(
                    HUGGINGFACE_PROVIDER,
                    "Gradio request failed ({0}): {1}".format(
                        type(exc).__name__,
                        self._sanitize_provider_exception(exc),
                    ),
                ) from exc
            return self._extract_gradio_glb(result, api_token=api_token)

    async def _generate_with_huggingface(
        self,
        image_bytes: bytes,
        api_token: str,
        space_id: Optional[str] = None,
    ) -> bytes:
        event_loop = asyncio.get_running_loop()
        selected_space_id = space_id or self.settings.HUGGINGFACE_SPACE_ID
        try:
            return await asyncio.wait_for(
                event_loop.run_in_executor(
                    None,
                    self._generate_with_huggingface_sync,
                    image_bytes,
                    api_token,
                    selected_space_id,
                ),
                timeout=self.settings.HUGGINGFACE_GRADIO_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError as exc:
            raise ProviderRequestError(
                HUGGINGFACE_PROVIDER,
                "Gradio Space request timed out",
            ) from exc

    def _load_fallback_glb(self) -> bytes:
        try:
            fallback_bytes = FALLBACK_GLB_PATH.read_bytes()
            validate_glb(
                fallback_bytes, self.settings.MAX_GENERATED_GLB_BYTES
            )
            return fallback_bytes
        except (OSError, ValueError) as exc:
            LOGGER.error(
                "Fallback GLB fixture is unavailable; using embedded emergency mesh",
                extra={
                    "event": "fallback_glb_fixture_failed",
                    "fixture_path": str(FALLBACK_GLB_PATH),
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
            )
            fallback_bytes = build_fallback_sofa_glb()
            validate_glb(
                fallback_bytes, self.settings.MAX_GENERATED_GLB_BYTES
            )
            return fallback_bytes

    async def generate_mesh_from_images_result(
        self, source_images: Sequence[bytes]
    ) -> GeometryGenerationResult:
        """Generate geometry from one or more views with explicit provenance."""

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
            if len(source_image) > self.settings.MAX_UPLOAD_BYTES:
                raise ValueError(
                    "source image exceeds maximum upload size of {0} bytes".format(
                        self.settings.MAX_UPLOAD_BYTES
                    )
                )
            self._detect_image_type(source_image)

        source_count = len(source_images)
        provider_errors = []  # type: List[str]
        tripo_api_key = self._secret_value(self.settings.TRIPO3D_API_KEY)
        meshy_api_key = self._secret_value(self.settings.MESHY_API_KEY)
        huggingface_token = self._secret_value(
            self.settings.HUGGINGFACE_API_TOKEN
        ) or self._secret_value(
            self.settings.HUGGINGFACE_API_KEY
        ) or self._secret_value(self.settings.HF_TOKEN)

        if tripo_api_key is not None:
            try:
                model_bytes = await self._generate_with_tripo_images(
                    source_images, tripo_api_key
                )
                LOGGER.info(
                    "Geometry generated successfully",
                    extra={
                        "event": "geometry_generated",
                        "provider": TRIPO_PROVIDER,
                        "glb_bytes": len(model_bytes),
                        "source_count": source_count,
                    },
                )
                return GeometryGenerationResult(
                    glb_bytes=model_bytes,
                    provider=TRIPO_PROVIDER,
                    fallback_used=False,
                    source_count=source_count,
                )
            except Exception as exc:
                error_message = self._sanitize_provider_exception(exc)
                provider_errors.append(
                    "{0}: {1}".format(TRIPO_PROVIDER, error_message)
                )
                LOGGER.exception(
                    "Tripo3D geometry generation failed; error_type=%s "
                    "error=%s fallback_enabled=%s",
                    type(exc).__name__,
                    error_message,
                    self.settings.FALLBACK_TO_MOCK,
                    extra={
                        "event": "geometry_provider_failed",
                        "provider": TRIPO_PROVIDER,
                        "error_type": type(exc).__name__,
                        "error_message": error_message,
                        "fallback_enabled": self.settings.FALLBACK_TO_MOCK,
                    },
                )

        if meshy_api_key is not None:
            try:
                adapter = self._meshy_adapter
                if adapter is None:
                    adapter = MeshyAdapter(
                        api_key=meshy_api_key,
                        settings=self.settings,
                        http_client=self._http_client,
                    )
                meshy_result = await adapter.generate_from_images(
                    source_images
                )
                LOGGER.info(
                    "Geometry generated successfully",
                    extra={
                        "event": "geometry_generated",
                        "provider": MESHY_PROVIDER,
                        "glb_bytes": len(meshy_result.glb_bytes),
                        "source_count": source_count,
                    },
                )
                return GeometryGenerationResult(
                    glb_bytes=meshy_result.glb_bytes,
                    provider=MESHY_PROVIDER,
                    fallback_used=False,
                    source_count=source_count,
                    provider_errors=tuple(provider_errors),
                    usdz_bytes=meshy_result.usdz_bytes,
                )
            except Exception as exc:
                error_message = self._sanitize_provider_exception(exc)
                provider_errors.append(
                    "{0}: {1}".format(MESHY_PROVIDER, error_message)
                )
                LOGGER.exception(
                    "Meshy geometry generation failed; error_type=%s "
                    "error=%s fallback_enabled=%s",
                    type(exc).__name__,
                    error_message,
                    self.settings.FALLBACK_TO_MOCK,
                    extra={
                        "event": "geometry_provider_failed",
                        "provider": MESHY_PROVIDER,
                        "error_type": type(exc).__name__,
                        "error_message": error_message,
                        "fallback_enabled": self.settings.FALLBACK_TO_MOCK,
                    },
                )

        if huggingface_token is not None:
            provider_input = (
                source_images[0]
                if len(source_images) == 1
                else self._compose_multiview_image(source_images)
            )
            for space_id in self.settings.huggingface_space_ids:
                try:
                    model_bytes = await self._generate_with_huggingface(
                        provider_input, huggingface_token, space_id
                    )
                    LOGGER.info(
                        "Geometry generated successfully",
                        extra={
                            "event": "geometry_generated",
                            "provider": HUGGINGFACE_PROVIDER,
                            "space_id": space_id,
                            "glb_bytes": len(model_bytes),
                            "source_count": source_count,
                        },
                    )
                    return GeometryGenerationResult(
                        glb_bytes=model_bytes,
                        provider="{0}:{1}".format(
                            HUGGINGFACE_PROVIDER, space_id
                        ),
                        fallback_used=False,
                        source_count=source_count,
                        provider_errors=tuple(provider_errors),
                    )
                except Exception as exc:
                    error_message = self._sanitize_provider_exception(exc)
                    provider_errors.append(
                        "{0}:{1}: {2}".format(
                            HUGGINGFACE_PROVIDER, space_id, error_message
                        )
                    )
                    LOGGER.exception(
                        "Hugging Face geometry generation failed; space=%s "
                        "endpoint=%s error_type=%s error=%s "
                        "fallback_enabled=%s",
                        space_id,
                        self.settings.HUGGINGFACE_GRADIO_API_NAME,
                        type(exc).__name__,
                        error_message,
                        self.settings.FALLBACK_TO_MOCK,
                        extra={
                            "event": "geometry_provider_failed",
                            "provider": HUGGINGFACE_PROVIDER,
                            "space_id": space_id,
                            "error_type": type(exc).__name__,
                            "error_message": error_message,
                            "fallback_enabled": self.settings.FALLBACK_TO_MOCK,
                        },
                    )
        elif tripo_api_key is None and meshy_api_key is None:
            LOGGER.warning(
                "No remote geometry credentials configured; accepted=%s "
                "fallback_enabled=%s",
                ",".join(
                    (
                        "TRIPO3D_API_KEY",
                        "MESHY_API_KEY",
                        "HUGGINGFACE_API_TOKEN",
                        "HUGGINGFACE_API_KEY",
                        "HF_TOKEN",
                    )
                ),
                self.settings.FALLBACK_TO_MOCK,
                extra={
                    "event": "geometry_credentials_missing",
                    "accepted_environment_variables": [
                        "TRIPO3D_API_KEY",
                        "MESHY_API_KEY",
                        "HUGGINGFACE_API_TOKEN",
                        "HUGGINGFACE_API_KEY",
                        "HF_TOKEN",
                    ],
                    "fallback_enabled": self.settings.FALLBACK_TO_MOCK,
                },
            )

        if self.settings.FALLBACK_TO_MOCK:
            fallback_bytes = self._load_fallback_glb()
            LOGGER.warning(
                "Using offline fallback geometry; fixture=%s bytes=%s "
                "provider_failure_count=%s",
                str(FALLBACK_GLB_PATH),
                len(fallback_bytes),
                len(provider_errors),
                extra={
                    "event": "geometry_fallback_used",
                    "provider": FALLBACK_PROVIDER,
                    "glb_bytes": len(fallback_bytes),
                    "provider_failure_count": len(provider_errors),
                    "source_count": source_count,
                },
            )
            return GeometryGenerationResult(
                glb_bytes=fallback_bytes,
                provider=FALLBACK_PROVIDER,
                fallback_used=True,
                source_count=source_count,
                provider_errors=tuple(provider_errors),
            )

        if not provider_errors:
            provider_errors.append("no geometry provider credentials configured")
        raise GeometryGenerationError(
            "all configured geometry providers failed and fallback is disabled",
            provider_errors,
        )

    async def generate_mesh_from_image_result(
        self, image_bytes: bytes
    ) -> GeometryGenerationResult:
        """Generate one model and retain provider provenance."""

        return await self.generate_mesh_from_images_result([image_bytes])

    async def generate_mesh_from_images(
        self, source_images: Sequence[bytes]
    ) -> bytes:
        """Backward-compatible bytes-only multiview generation adapter."""

        result = await self.generate_mesh_from_images_result(source_images)
        return result.glb_bytes

    async def generate_mesh_from_image(self, image_bytes: bytes) -> bytes:
        """Backward-compatible bytes-only single-image generation adapter."""

        result = await self.generate_mesh_from_image_result(image_bytes)
        return result.glb_bytes


__all__ = [
    "FALLBACK_GLB_PATH",
    "GeometryBounds",
    "GeometryDimensions",
    "GeometryGenerationError",
    "GeometryGenerationResult",
    "GeometryGenerator",
    "build_minimal_triangle_glb",
    "apply_uniform_scale_to_glb",
    "extract_glb_bounds",
    "extract_glb_dimensions",
    "validate_glb",
]
