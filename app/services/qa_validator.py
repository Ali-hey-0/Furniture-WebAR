"""Automated geometry, texture, and aggregate payload QA gates."""

import json
import struct
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from app.config import Settings
from app.schemas.calibration import OperatorDimensions
from app.services.geometry.scale_calibrator import ScaleCalibrator
from app.services.geometry_service import extract_glb_bounds, validate_glb
from app.services.texture_service import KTX2_IDENTIFIER, validate_ktx2


PNG_IDENTIFIER = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class QAResult:
    """Immutable outcome from one QA gate."""

    passed: bool
    errors: Tuple[str, ...]
    metrics: Dict[str, Any]

    @property
    def qa_passed(self) -> bool:
        """Compatibility alias suited to manifest naming."""

        return self.passed


class QAGateValidator:
    """Apply structural and payload limits before any asset is published."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        max_triangles: Optional[int] = None,
        max_vertices: Optional[int] = None,
        max_total_bytes: Optional[int] = None,
        scale_tolerance_ratio: Optional[float] = None,
    ) -> None:
        self.settings = settings or Settings()
        self.max_triangles = (
            int(max_triangles)
            if max_triangles is not None
            else self.settings.QA_MAX_TRIANGLES
        )
        self.max_vertices = (
            int(max_vertices)
            if max_vertices is not None
            else self.settings.QA_MAX_VERTICES
        )
        self.max_total_bytes = (
            int(max_total_bytes)
            if max_total_bytes is not None
            else self.settings.QA_MAX_TOTAL_BYTES
        )
        self.scale_tolerance_ratio = (
            float(scale_tolerance_ratio)
            if scale_tolerance_ratio is not None
            else self.settings.QA_SCALE_TOLERANCE_RATIO
        )
        for field_name, value in (
            ("max_triangles", self.max_triangles),
            ("max_vertices", self.max_vertices),
            ("max_total_bytes", self.max_total_bytes),
        ):
            if value <= 0:
                raise ValueError("{0} must be positive".format(field_name))
        if not 0.0 < self.scale_tolerance_ratio <= 1.0:
            raise ValueError(
                "scale_tolerance_ratio must be greater than 0 and at most 1"
            )

    @staticmethod
    def _result(
        errors: List[str], metrics: Dict[str, Any]
    ) -> QAResult:
        return QAResult(
            passed=not errors,
            errors=tuple(errors),
            metrics=dict(metrics),
        )

    @staticmethod
    def _extract_glb_document(glb_bytes: bytes) -> Dict[str, Any]:
        validate_glb(glb_bytes)
        json_chunk_length, json_chunk_type = struct.unpack_from(
            "<II", glb_bytes, 12
        )
        if json_chunk_type != 0x4E4F534A:
            raise ValueError("first GLB chunk is not JSON")
        json_start = 20
        json_end = json_start + json_chunk_length
        try:
            payload = glb_bytes[json_start:json_end].rstrip(
                b" \t\r\n\x00"
            )
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("GLB JSON document is invalid") from exc
        if not isinstance(document, dict):
            raise ValueError("GLB JSON root must be an object")
        return document

    @staticmethod
    def _accessor_count(
        accessors: List[Any], accessor_index: Any, field_name: str
    ) -> int:
        if (
            isinstance(accessor_index, bool)
            or not isinstance(accessor_index, int)
            or accessor_index < 0
            or accessor_index >= len(accessors)
        ):
            raise ValueError(
                "{0} references an invalid accessor".format(field_name)
            )
        accessor = accessors[accessor_index]
        if not isinstance(accessor, dict):
            raise ValueError(
                "{0} accessor must be an object".format(field_name)
            )
        count = accessor.get("count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(
                "{0} accessor count must be a non-negative integer".format(
                    field_name
                )
            )
        return count

    @classmethod
    def _primitive_counts(
        cls, primitive: Dict[str, Any], accessors: List[Any]
    ) -> Tuple[int, int]:
        attributes = primitive.get("attributes")
        if not isinstance(attributes, dict) or "POSITION" not in attributes:
            raise ValueError("mesh primitive is missing POSITION")
        vertex_count = cls._accessor_count(
            accessors, attributes["POSITION"], "POSITION"
        )
        element_count = vertex_count
        if "indices" in primitive:
            element_count = cls._accessor_count(
                accessors, primitive["indices"], "indices"
            )

        mode = primitive.get("mode", 4)
        if isinstance(mode, bool) or not isinstance(mode, int):
            raise ValueError("mesh primitive mode must be an integer")
        if mode == 4:
            if element_count % 3 != 0:
                raise ValueError(
                    "TRIANGLES primitive element count must be divisible by 3"
                )
            triangle_count = element_count // 3
        elif mode in (5, 6):
            triangle_count = max(0, element_count - 2)
        else:
            triangle_count = 0
        return vertex_count, triangle_count

    def validate_geometry(self, glb_bytes: bytes) -> QAResult:
        """Validate GLB zoning and metadata-derived mesh complexity."""

        errors = []  # type: List[str]
        metrics = {
            "byte_length": len(glb_bytes)
            if isinstance(glb_bytes, bytes)
            else 0,
            "vertex_count": 0,
            "triangle_count": 0,
            "zone_body_present": False,
            "zone_legs_present": False,
        }  # type: Dict[str, Any]
        try:
            document = self._extract_glb_document(glb_bytes)
        except (TypeError, ValueError) as exc:
            errors.append(str(exc))
            return self._result(errors, metrics)

        nodes = document.get("nodes", [])
        if not isinstance(nodes, list):
            errors.append("GLB nodes must be an array")
            nodes = []
        node_names = {
            node.get("name")
            for node in nodes
            if isinstance(node, dict) and isinstance(node.get("name"), str)
        }
        metrics["zone_body_present"] = "zone_body" in node_names
        metrics["zone_legs_present"] = "zone_legs" in node_names
        if not metrics["zone_body_present"]:
            errors.append("GLB must contain a node named zone_body")

        meshes = document.get("meshes", [])
        accessors = document.get("accessors", [])
        if not isinstance(meshes, list) or not meshes:
            errors.append("GLB must contain at least one mesh")
            meshes = []
        if not isinstance(accessors, list):
            errors.append("GLB accessors must be an array")
            accessors = []

        primitive_count = 0
        for mesh_index, mesh in enumerate(meshes):
            if not isinstance(mesh, dict):
                errors.append(
                    "mesh {0} must be an object".format(mesh_index)
                )
                continue
            primitives = mesh.get("primitives")
            if not isinstance(primitives, list) or not primitives:
                errors.append(
                    "mesh {0} must contain primitives".format(mesh_index)
                )
                continue
            for primitive_index, primitive in enumerate(primitives):
                primitive_count += 1
                if not isinstance(primitive, dict):
                    errors.append(
                        "mesh {0} primitive {1} must be an object".format(
                            mesh_index, primitive_index
                        )
                    )
                    continue
                try:
                    vertices, triangles = self._primitive_counts(
                        primitive, accessors
                    )
                except ValueError as exc:
                    errors.append(
                        "mesh {0} primitive {1}: {2}".format(
                            mesh_index, primitive_index, exc
                        )
                    )
                    continue
                metrics["vertex_count"] += vertices
                metrics["triangle_count"] += triangles

        metrics["primitive_count"] = primitive_count
        if primitive_count == 0:
            errors.append("GLB must contain at least one mesh primitive")
        if metrics["vertex_count"] > self.max_vertices:
            errors.append(
                "vertex count {0} exceeds limit {1}".format(
                    metrics["vertex_count"], self.max_vertices
                )
            )
        # The product constraint is strictly less than 150k by default.
        if metrics["triangle_count"] >= self.max_triangles:
            errors.append(
                "triangle count {0} must be less than {1}".format(
                    metrics["triangle_count"], self.max_triangles
                )
            )
        metrics["max_vertices"] = self.max_vertices
        metrics["max_triangles_exclusive"] = self.max_triangles
        return self._result(errors, metrics)

    def validate_texture(self, texture_bytes: bytes) -> QAResult:
        """Validate KTX2 or explicitly permitted PNG/WebP fallback headers."""

        errors = []  # type: List[str]
        metrics = {
            "byte_length": len(texture_bytes)
            if isinstance(texture_bytes, bytes)
            else 0,
            "format": "unknown",
        }  # type: Dict[str, Any]
        if not isinstance(texture_bytes, bytes):
            errors.append("texture payload must be bytes")
            return self._result(errors, metrics)
        if not texture_bytes:
            errors.append("texture payload must not be empty")
            return self._result(errors, metrics)

        if texture_bytes.startswith(KTX2_IDENTIFIER):
            metrics["format"] = "ktx2"
            try:
                validate_ktx2(texture_bytes)
            except (TypeError, ValueError) as exc:
                errors.append(str(exc))
        elif texture_bytes.startswith(PNG_IDENTIFIER):
            metrics["format"] = "png_fallback"
        elif (
            len(texture_bytes) >= 12
            and texture_bytes[:4] == b"RIFF"
            and texture_bytes[8:12] == b"WEBP"
        ):
            metrics["format"] = "webp_fallback"
        else:
            errors.append("texture has no valid KTX2, PNG, or WebP header")
        return self._result(errors, metrics)

    def validate_dimensions(
        self,
        glb_bytes: bytes,
        expected: OperatorDimensions,
    ) -> QAResult:
        """Compare final GLB extents with authoritative operator dimensions."""

        if not isinstance(expected, OperatorDimensions):
            raise TypeError("expected must be OperatorDimensions")
        errors = []  # type: List[str]
        expected_values = {
            "width_m": expected.length_m,
            "height_m": expected.height_m,
            "depth_m": expected.width_m,
        }
        try:
            measured = ScaleCalibrator().inspect_dimensions(glb_bytes)
            bounds = extract_glb_bounds(glb_bytes)
        except (TypeError, ValueError) as exc:
            return self._result(
                [str(exc)],
                {
                    "tolerance_ratio": self.scale_tolerance_ratio,
                    "within_tolerance": False,
                },
            )
        measured_values = {
            "width_m": measured.length_m,
            "height_m": measured.height_m,
            "depth_m": measured.width_m,
        }
        variance_ratios = {
            key: abs(measured_values[key] - expected_values[key])
            / expected_values[key]
            for key in expected_values
        }
        for key, variance in variance_ratios.items():
            if variance > self.scale_tolerance_ratio:
                errors.append(
                    "{0} variance {1:.2%} exceeds tolerance {2:.2%}".format(
                        key, variance, self.scale_tolerance_ratio
                    )
                )
        ground_offset_m = abs(float(bounds.minimum_m[1]))
        if ground_offset_m > 1.0e-4:
            errors.append(
                "ground offset {0:.6f} m exceeds tolerance 0.0001 m".format(
                    ground_offset_m
                )
            )
        metrics = {
            "tolerance_ratio": self.scale_tolerance_ratio,
            "within_tolerance": not errors,
            "expected_dimensions": expected_values,
            "measured_dimensions": measured_values,
            "variance_ratios": variance_ratios,
            "maximum_variance_ratio": max(variance_ratios.values()),
            "ground_axis": "Y",
            "ground_offset_m": ground_offset_m,
        }
        return self._result(errors, metrics)

    def validate_total_budget(self, total_bytes: int) -> QAResult:
        """Enforce the aggregate binary budget across geometry and textures."""

        errors = []  # type: List[str]
        if isinstance(total_bytes, bool) or not isinstance(total_bytes, int):
            errors.append("total_bytes must be an integer")
            normalized_total = 0
        elif total_bytes < 0:
            errors.append("total_bytes must not be negative")
            normalized_total = total_bytes
        else:
            normalized_total = total_bytes
            if total_bytes > self.max_total_bytes:
                errors.append(
                    "aggregate payload {0} bytes exceeds budget {1} bytes".format(
                        total_bytes, self.max_total_bytes
                    )
                )
        metrics = {
            "total_bytes": normalized_total,
            "maximum_bytes": self.max_total_bytes,
            "payload_size_mb": round(
                max(0, normalized_total) / float(1024 * 1024), 6
            ),
        }
        return self._result(errors, metrics)


__all__ = ["PNG_IDENTIFIER", "QAGateValidator", "QAResult"]
