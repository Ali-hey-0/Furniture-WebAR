"""Exact operator-driven metric scaling and glTF Y-up ground alignment."""

import json
import math
import struct
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

import numpy as np

from app.services.geometry_service import (
    extract_glb_bounds,
    validate_glb,
)


MIN_DIMENSION_CM = 0.1
MAX_DIMENSION_CM = 10_000.0
MIN_AXIS_EXTENT = 1.0e-8
MIN_SCALE_FACTOR = 1.0e-8
MAX_SCALE_FACTOR = 1.0e8


class ScaleCalibrationError(ValueError):
    """Raised when exact metric calibration cannot be applied safely."""


@dataclass(frozen=True)
class MeshPhysicalDimensions:
    """Furniture dimensions using product semantics rather than axis names."""

    length_m: float
    width_m: float
    height_m: float

    def as_dict(self) -> Dict[str, float]:
        return {
            "length_m": self.length_m,
            "width_m": self.width_m,
            "height_m": self.height_m,
        }


@dataclass(frozen=True)
class CalibratedAsset:
    """Calibrated GLB and reproducible transformation diagnostics."""

    glb_bytes: bytes
    original_dimensions: MeshPhysicalDimensions
    calibrated_dimensions: MeshPhysicalDimensions
    scale_factors: Tuple[float, float, float]
    transformation_matrix: np.ndarray
    ground_axis: str
    ground_offset_m: float


class ScaleCalibrator:
    """Scale a GLB to exact operator dimensions in metre-based glTF space.

    glTF is Y-up. Product length maps to X, product height maps to Y, and
    product width/depth maps to Z. The calibrated origin is bottom-centre:
    X/Z are centred around zero and the lowest Y coordinate equals zero.
    """

    @staticmethod
    def _dimension_cm(value: Any, field_name: str) -> float:
        if isinstance(value, bool):
            raise ScaleCalibrationError(
                "{0} must be numeric".format(field_name)
            )
        try:
            normalized = float(value)
        except (TypeError, ValueError) as exc:
            raise ScaleCalibrationError(
                "{0} must be numeric".format(field_name)
            ) from exc
        if (
            not math.isfinite(normalized)
            or normalized < MIN_DIMENSION_CM
            or normalized > MAX_DIMENSION_CM
        ):
            raise ScaleCalibrationError(
                "{0} must be between {1} and {2} centimetres".format(
                    field_name, MIN_DIMENSION_CM, MAX_DIMENSION_CM
                )
            )
        return normalized

    @staticmethod
    def _document(glb_bytes: bytes) -> Tuple[Dict[str, Any], bytes]:
        validate_glb(glb_bytes)
        json_length, json_type = struct.unpack_from("<II", glb_bytes, 12)
        if json_type != 0x4E4F534A:
            raise ScaleCalibrationError("GLB first chunk must be JSON")
        json_end = 20 + json_length
        try:
            document = json.loads(
                glb_bytes[20:json_end]
                .rstrip(b" \t\r\n\x00")
                .decode("utf-8")
            )
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ScaleCalibrationError(
                "GLB JSON document is invalid"
            ) from exc
        if not isinstance(document, dict):
            raise ScaleCalibrationError("GLB JSON root must be an object")
        return document, glb_bytes[json_end:]

    @staticmethod
    def _active_scene_roots(document: Dict[str, Any]) -> List[int]:
        nodes = document.get("nodes")
        if not isinstance(nodes, list) or not nodes:
            raise ScaleCalibrationError("GLB must contain scene nodes")
        scenes = document.get("scenes")
        scene_index = document.get("scene", 0)
        if not isinstance(scenes, list) or not scenes:
            document["scenes"] = [{"nodes": list(range(len(nodes)))}]
            document["scene"] = 0
            return list(range(len(nodes)))
        if (
            isinstance(scene_index, bool)
            or not isinstance(scene_index, int)
            or scene_index < 0
            or scene_index >= len(scenes)
            or not isinstance(scenes[scene_index], dict)
        ):
            raise ScaleCalibrationError("GLB active scene is invalid")
        roots = scenes[scene_index].get("nodes", [])
        if not isinstance(roots, list):
            raise ScaleCalibrationError("GLB scene roots must be an array")
        normalized_roots = []
        for root_index in roots:
            if (
                isinstance(root_index, bool)
                or not isinstance(root_index, int)
                or root_index < 0
                or root_index >= len(nodes)
            ):
                raise ScaleCalibrationError(
                    "GLB scene references an invalid root node"
                )
            normalized_roots.append(root_index)
        if not normalized_roots:
            child_indices = {
                child
                for node in nodes
                if isinstance(node, dict)
                for child in node.get("children", [])
                if isinstance(child, int)
            }
            normalized_roots = [
                index
                for index in range(len(nodes))
                if index not in child_indices
            ]
        if not normalized_roots:
            raise ScaleCalibrationError("GLB has no calibratable scene roots")
        return normalized_roots

    @staticmethod
    def _serialize(
        document: Dict[str, Any], remaining_chunks: bytes
    ) -> bytes:
        json_payload = json.dumps(
            document, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")
        json_payload += b" " * ((4 - len(json_payload) % 4) % 4)
        json_chunk = (
            struct.pack("<II", len(json_payload), 0x4E4F534A)
            + json_payload
        )
        total_length = 12 + len(json_chunk) + len(remaining_chunks)
        output = (
            b"glTF"
            + struct.pack("<II", 2, total_length)
            + json_chunk
            + remaining_chunks
        )
        validate_glb(output)
        return output

    def inspect_dimensions(self, glb_bytes: bytes) -> MeshPhysicalDimensions:
        bounds = extract_glb_bounds(glb_bytes)
        extents_m = bounds.extents_m
        return MeshPhysicalDimensions(
            length_m=round(float(extents_m[0]), 6),
            width_m=round(float(extents_m[2]), 6),
            height_m=round(float(extents_m[1]), 6),
        )

    def calibrate(
        self,
        glb_bytes: bytes,
        length_cm: float,
        width_cm: float,
        height_cm: float,
    ) -> CalibratedAsset:
        """Return an exact metre-scale GLB grounded at its bottom centre."""

        target_length_m = self._dimension_cm(
            length_cm, "length_cm"
        ) / 100.0
        target_width_m = self._dimension_cm(
            width_cm, "width_cm"
        ) / 100.0
        target_height_m = self._dimension_cm(
            height_cm, "height_cm"
        ) / 100.0
        bounds = extract_glb_bounds(glb_bytes)
        raw_extents = np.asarray(bounds.extents, dtype=np.float64)
        if (
            raw_extents.shape != (3,)
            or not np.all(np.isfinite(raw_extents))
            or np.any(raw_extents <= MIN_AXIS_EXTENT)
        ):
            raise ScaleCalibrationError(
                "GLB must have non-degenerate X, Y, and Z extents"
            )

        target_xyz = np.asarray(
            [target_length_m, target_height_m, target_width_m],
            dtype=np.float64,
        )
        scale_xyz = target_xyz / raw_extents
        if (
            not np.all(np.isfinite(scale_xyz))
            or np.any(scale_xyz < MIN_SCALE_FACTOR)
            or np.any(scale_xyz > MAX_SCALE_FACTOR)
        ):
            raise ScaleCalibrationError(
                "required axis scale is outside safe bounds"
            )

        minimum = np.asarray(bounds.minimum, dtype=np.float64)
        maximum = np.asarray(bounds.maximum, dtype=np.float64)
        centre_x = (minimum[0] + maximum[0]) * 0.5
        centre_z = (minimum[2] + maximum[2]) * 0.5
        transformation = np.diag(
            [scale_xyz[0], scale_xyz[1], scale_xyz[2], 1.0]
        )
        transformation[:3, 3] = np.asarray(
            [
                -centre_x * scale_xyz[0],
                -minimum[1] * scale_xyz[1],
                -centre_z * scale_xyz[2],
            ],
            dtype=np.float64,
        )

        document, remaining_chunks = self._document(glb_bytes)
        root_indices = self._active_scene_roots(document)
        nodes = document["nodes"]
        calibration_node_index = len(nodes)
        nodes.append(
            {
                "name": "metric_calibration_root",
                "children": root_indices,
                "matrix": transformation.reshape(
                    16, order="F"
                ).tolist(),
                "extras": {
                    "ground_axis": "Y",
                    "origin": "bottom-center",
                },
            }
        )
        scene_index = int(document.get("scene", 0))
        document["scenes"][scene_index]["nodes"] = [
            calibration_node_index
        ]
        asset = document.setdefault("asset", {})
        if not isinstance(asset, dict):
            raise ScaleCalibrationError("GLB asset metadata is invalid")
        extras = asset.setdefault("extras", {})
        if not isinstance(extras, dict):
            extras = {}
            asset["extras"] = extras
        extras.update(
            {
                "units": "meters",
                "metric_calibration": "operator_dimensions",
                "operator_dimensions_cm": {
                    "length": round(target_length_m * 100.0, 6),
                    "width": round(target_width_m * 100.0, 6),
                    "height": round(target_height_m * 100.0, 6),
                },
                "axis_scale_factors": [
                    float(value) for value in scale_xyz
                ],
                "ground_axis": "Y",
                "origin": "bottom-center",
            }
        )

        calibrated_glb = self._serialize(document, remaining_chunks)
        calibrated_bounds = extract_glb_bounds(calibrated_glb)
        calibrated_dimensions = self.inspect_dimensions(calibrated_glb)
        ground_offset = abs(float(calibrated_bounds.minimum_m[1]))
        return CalibratedAsset(
            glb_bytes=calibrated_glb,
            original_dimensions=MeshPhysicalDimensions(
                length_m=round(
                    float(bounds.extents_m[0]), 6
                ),
                width_m=round(
                    float(bounds.extents_m[2]), 6
                ),
                height_m=round(
                    float(bounds.extents_m[1]), 6
                ),
            ),
            calibrated_dimensions=calibrated_dimensions,
            scale_factors=tuple(float(value) for value in scale_xyz),
            transformation_matrix=transformation.copy(),
            ground_axis="Y",
            ground_offset_m=ground_offset,
        )


__all__ = [
    "CalibratedAsset",
    "MeshPhysicalDimensions",
    "ScaleCalibrator",
    "ScaleCalibrationError",
]
