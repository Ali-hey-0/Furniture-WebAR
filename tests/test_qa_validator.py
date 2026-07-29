"""Tests for GLB structure, texture format, and payload budget QA gates."""

import json
import struct
from typing import Any, Callable, Dict

from app.config import Settings
from app.schemas.calibration import OperatorDimensions
from app.services.fallback_geometry import build_fallback_sofa_glb
from app.services.geometry.scale_calibrator import ScaleCalibrator
from app.services.geometry_service import build_minimal_triangle_glb
from app.services.qa_validator import QAGateValidator
from app.services.texture_service import build_fallback_ktx2


def _settings(**overrides: Any) -> Settings:
    values = {
        "QA_MAX_TRIANGLES": 150_000,
        "QA_MAX_VERTICES": 300_000,
        "QA_MAX_TOTAL_BYTES": 5 * 1024 * 1024,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _rewrite_glb_document(
    mutate: Callable[[Dict[str, Any]], None]
) -> bytes:
    source = build_minimal_triangle_glb()
    json_length, json_type = struct.unpack_from("<II", source, 12)
    assert json_type == 0x4E4F534A
    document = json.loads(
        source[20 : 20 + json_length].decode("utf-8").rstrip(" ")
    )
    mutate(document)
    json_payload = json.dumps(
        document, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    json_payload += b" " * ((4 - len(json_payload) % 4) % 4)
    remaining_chunks = source[20 + json_length :]
    json_chunk = (
        struct.pack("<II", len(json_payload), 0x4E4F534A)
        + json_payload
    )
    total_length = 12 + len(json_chunk) + len(remaining_chunks)
    return (
        b"glTF"
        + struct.pack("<II", 2, total_length)
        + json_chunk
        + remaining_chunks
    )


def _zoned_glb(include_legs: bool = False) -> bytes:
    def mutate(document: Dict[str, Any]) -> None:
        document["nodes"][0]["name"] = "zone_body"
        if include_legs:
            document["nodes"].append({"mesh": 0, "name": "zone_legs"})

    return _rewrite_glb_document(mutate)


def test_geometry_gate_accepts_body_and_optional_legs_zones() -> None:
    result = QAGateValidator(settings=_settings()).validate_geometry(
        _zoned_glb(include_legs=True)
    )

    assert result.passed
    assert result.qa_passed
    assert result.errors == ()
    assert result.metrics["zone_body_present"] is True
    assert result.metrics["zone_legs_present"] is True
    assert result.metrics["vertex_count"] == 3
    assert result.metrics["triangle_count"] == 1


def test_geometry_gate_rejects_missing_body_zone() -> None:
    result = QAGateValidator(settings=_settings()).validate_geometry(
        build_minimal_triangle_glb()
    )

    assert not result.passed
    assert any("zone_body" in error for error in result.errors)


def test_geometry_gate_enforces_exclusive_triangle_limit() -> None:
    validator = QAGateValidator(
        settings=_settings(),
        max_triangles=1,
    )

    result = validator.validate_geometry(_zoned_glb())

    assert not result.passed
    assert result.metrics["triangle_count"] == 1
    assert any("less than 1" in error for error in result.errors)


def test_geometry_gate_returns_failure_for_corrupt_glb() -> None:
    result = QAGateValidator(settings=_settings()).validate_geometry(
        b"not-a-glb"
    )

    assert not result.passed
    assert result.metrics["triangle_count"] == 0
    assert result.errors


def test_texture_gate_accepts_ktx2_png_and_webp_fallbacks() -> None:
    png_bytes = b"\x89PNG\r\n\x1a\nsynthetic"
    ktx2_bytes = build_fallback_ktx2(
        png_bytes,
        width=1,
        height=1,
        map_type="albedo",
    )
    webp_bytes = b"RIFF\x04\x00\x00\x00WEBP"
    validator = QAGateValidator(settings=_settings())

    ktx2_result = validator.validate_texture(ktx2_bytes)
    png_result = validator.validate_texture(png_bytes)
    webp_result = validator.validate_texture(webp_bytes)

    assert ktx2_result.passed
    assert ktx2_result.metrics["format"] == "ktx2"
    assert png_result.passed
    assert png_result.metrics["format"] == "png_fallback"
    assert webp_result.passed
    assert webp_result.metrics["format"] == "webp_fallback"


def test_texture_gate_rejects_bad_or_truncated_headers() -> None:
    validator = QAGateValidator(settings=_settings())

    invalid_result = validator.validate_texture(b"GIF89a")
    truncated_result = validator.validate_texture(
        b"\xABKTX 20\xBB\r\n\x1A\n"
    )

    assert not invalid_result.passed
    assert not truncated_result.passed


def test_budget_gate_accepts_exact_limit_and_rejects_one_byte_over() -> None:
    maximum = 5 * 1024 * 1024
    validator = QAGateValidator(settings=_settings())

    exact_result = validator.validate_total_budget(maximum)
    over_result = validator.validate_total_budget(maximum + 1)

    assert exact_result.passed
    assert exact_result.metrics["payload_size_mb"] == 5.0
    assert not over_result.passed
    assert any("exceeds budget" in error for error in over_result.errors)


def test_dimension_gate_accepts_calibrated_asset_within_five_percent() -> None:
    expected = OperatorDimensions(
        length=220.0, width=128.0, height=94.0, unit="cm"
    )
    calibrated = ScaleCalibrator().calibrate(
        build_fallback_sofa_glb(),
        length_cm=expected.length,
        width_cm=expected.width,
        height_cm=expected.height,
    )

    result = QAGateValidator(settings=_settings()).validate_dimensions(
        calibrated.glb_bytes, expected
    )

    assert result.passed
    assert result.metrics["within_tolerance"] is True
    assert result.metrics["maximum_variance_ratio"] < 0.01
    assert result.metrics["ground_offset_m"] == 0.0


def test_dimension_gate_reports_scale_warning_metrics_over_tolerance() -> None:
    result = QAGateValidator(settings=_settings()).validate_dimensions(
        build_fallback_sofa_glb(),
        OperatorDimensions(
            length=220.0,
            width=128.0,
            height=94.0,
            unit="cm",
        ),
    )

    assert not result.passed
    assert result.metrics["within_tolerance"] is False
    assert result.metrics["maximum_variance_ratio"] > 0.05
    assert any("variance" in error for error in result.errors)
