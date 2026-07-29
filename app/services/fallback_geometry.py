"""Deterministic, production-safe fallback furniture geometry.

The embedded model is deliberately small, correctly scaled in metres, and
already split into the material zones expected by the configurator.  It keeps
the complete pipeline and AR viewers useful when an external image-to-3D
provider is unavailable.
"""

import json
import struct
from typing import Any, Dict, List, Sequence, Tuple


Vector3 = Tuple[float, float, float]
Cuboid = Tuple[Vector3, Vector3]

GENERATOR_NAME = "Furniture WebAR offline fallback"
SOFA_DIMENSIONS_METERS = (2.20, 1.28, 0.94)


def _append_cuboid(
    positions: List[float],
    normals: List[float],
    uvs: List[float],
    indices: List[int],
    center: Vector3,
    size: Vector3,
) -> None:
    cx, cy, cz = center
    hx, hy, hz = (size[0] / 2.0, size[1] / 2.0, size[2] / 2.0)
    x0, x1 = cx - hx, cx + hx
    y0, y1 = cy - hy, cy + hy
    z0, z1 = cz - hz, cz + hz
    faces = (
        (((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)), (1.0, 0.0, 0.0)),
        (((x0, y0, z1), (x0, y1, z1), (x0, y1, z0), (x0, y0, z0)), (-1.0, 0.0, 0.0)),
        (((x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0)), (0.0, 1.0, 0.0)),
        (((x0, y0, z1), (x0, y0, z0), (x1, y0, z0), (x1, y0, z1)), (0.0, -1.0, 0.0)),
        (((x1, y0, z1), (x1, y1, z1), (x0, y1, z1), (x0, y0, z1)), (0.0, 0.0, 1.0)),
        (((x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0)), (0.0, 0.0, -1.0)),
    )  # type: Sequence[Tuple[Sequence[Vector3], Vector3]]
    face_uvs = ((0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0))

    for vertices, normal in faces:
        base_index = len(positions) // 3
        for vertex, uv in zip(vertices, face_uvs):
            positions.extend(vertex)
            normals.extend(normal)
            uvs.extend(uv)
        indices.extend(
            (
                base_index,
                base_index + 1,
                base_index + 2,
                base_index,
                base_index + 2,
                base_index + 3,
            )
        )


def _zone_geometry(cuboids: Sequence[Cuboid]) -> Dict[str, Any]:
    positions = []  # type: List[float]
    normals = []  # type: List[float]
    uvs = []  # type: List[float]
    indices = []  # type: List[int]
    for center, size in cuboids:
        _append_cuboid(positions, normals, uvs, indices, center, size)
    return {
        "positions": positions,
        "normals": normals,
        "uvs": uvs,
        "indices": indices,
    }


def _pad_binary(payload: bytearray) -> None:
    payload.extend(b"\x00" * ((4 - len(payload) % 4) % 4))


def _append_view(
    binary: bytearray,
    buffer_views: List[Dict[str, Any]],
    payload: bytes,
    target: int,
) -> int:
    _pad_binary(binary)
    offset = len(binary)
    binary.extend(payload)
    view_index = len(buffer_views)
    buffer_views.append(
        {
            "buffer": 0,
            "byteOffset": offset,
            "byteLength": len(payload),
            "target": target,
        }
    )
    return view_index


def build_fallback_sofa_glb() -> bytes:
    """Return a compact GLB sofa with ``zone_body`` and ``zone_legs`` nodes."""

    body = _zone_geometry(
        (
            ((0.0, 0.43, 0.0), (2.20, 0.28, 0.94)),
            ((0.0, 0.67, -0.04), (1.74, 0.20, 0.74)),
            ((0.0, 0.92, 0.35), (2.20, 0.72, 0.24)),
            ((-1.0, 0.69, 0.0), (0.20, 0.52, 0.94)),
            ((1.0, 0.69, 0.0), (0.20, 0.52, 0.94)),
        )
    )
    legs = _zone_geometry(
        tuple(
            ((x, 0.145, z), (0.16, 0.29, 0.16))
            for x in (-0.88, 0.88)
            for z in (-0.34, 0.34)
        )
    )

    binary = bytearray()
    buffer_views = []  # type: List[Dict[str, Any]]
    accessors = []  # type: List[Dict[str, Any]]
    meshes = []  # type: List[Dict[str, Any]]

    for zone_index, (zone_name, geometry) in enumerate(
        (("zone_body", body), ("zone_legs", legs))
    ):
        position_view = _append_view(
            binary,
            buffer_views,
            struct.pack(
                "<{0}f".format(len(geometry["positions"])),
                *geometry["positions"]
            ),
            34962,
        )
        normal_view = _append_view(
            binary,
            buffer_views,
            struct.pack(
                "<{0}f".format(len(geometry["normals"])),
                *geometry["normals"]
            ),
            34962,
        )
        uv_view = _append_view(
            binary,
            buffer_views,
            struct.pack(
                "<{0}f".format(len(geometry["uvs"])),
                *geometry["uvs"]
            ),
            34962,
        )
        index_view = _append_view(
            binary,
            buffer_views,
            struct.pack(
                "<{0}H".format(len(geometry["indices"])),
                *geometry["indices"]
            ),
            34963,
        )
        position_accessor = len(accessors)
        positions = geometry["positions"]
        accessors.extend(
            (
                {
                    "bufferView": position_view,
                    "componentType": 5126,
                    "count": len(positions) // 3,
                    "type": "VEC3",
                    "min": [
                        min(positions[axis::3]) for axis in range(3)
                    ],
                    "max": [
                        max(positions[axis::3]) for axis in range(3)
                    ],
                },
                {
                    "bufferView": normal_view,
                    "componentType": 5126,
                    "count": len(geometry["normals"]) // 3,
                    "type": "VEC3",
                },
                {
                    "bufferView": uv_view,
                    "componentType": 5126,
                    "count": len(geometry["uvs"]) // 2,
                    "type": "VEC2",
                },
                {
                    "bufferView": index_view,
                    "componentType": 5123,
                    "count": len(geometry["indices"]),
                    "type": "SCALAR",
                },
            )
        )
        meshes.append(
            {
                "name": zone_name,
                "primitives": [
                    {
                        "attributes": {
                            "POSITION": position_accessor,
                            "NORMAL": position_accessor + 1,
                            "TEXCOORD_0": position_accessor + 2,
                        },
                        "indices": position_accessor + 3,
                        "material": zone_index,
                        "mode": 4,
                    }
                ],
            }
        )

    _pad_binary(binary)
    document = {
        "asset": {
            "version": "2.0",
            "generator": GENERATOR_NAME,
            "extras": {
                "units": "meters",
                "fallback": True,
                "dimensions": {
                    "width": SOFA_DIMENSIONS_METERS[0],
                    "height": SOFA_DIMENSIONS_METERS[1],
                    "depth": SOFA_DIMENSIONS_METERS[2],
                },
            },
        },
        "scene": 0,
        "scenes": [{"name": "Fallback Sofa", "nodes": [0, 1]}],
        "nodes": [
            {
                "name": "zone_body",
                "mesh": 0,
                "rotation": [0.0, 1.0, 0.0, 0.0],
            },
            {
                "name": "zone_legs",
                "mesh": 1,
                "rotation": [0.0, 1.0, 0.0, 0.0],
            },
        ],
        "meshes": meshes,
        "materials": [
            {
                "name": "fallback_body_material",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.54, 0.28, 0.16, 1.0],
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.82,
                },
            },
            {
                "name": "fallback_legs_material",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.12, 0.07, 0.04, 1.0],
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.56,
                },
            },
        ],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    json_payload = json.dumps(
        document, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    json_payload += b" " * ((4 - len(json_payload) % 4) % 4)
    json_chunk = struct.pack("<II", len(json_payload), 0x4E4F534A) + json_payload
    binary_chunk = struct.pack("<II", len(binary), 0x004E4942) + bytes(binary)
    total_length = 12 + len(json_chunk) + len(binary_chunk)
    return (
        b"glTF"
        + struct.pack("<II", 2, total_length)
        + json_chunk
        + binary_chunk
    )


__all__ = [
    "GENERATOR_NAME",
    "SOFA_DIMENSIONS_METERS",
    "build_fallback_sofa_glb",
]
