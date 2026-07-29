"""Synthetic tests for PBR texture extraction and packing."""

import io
from dataclasses import FrozenInstanceError
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from pbr_pipeline import PBRMaterialResult, PBRTextureExtractor


def _synthetic_fabric(size: int = 96) -> np.ndarray:
    y_coordinates, x_coordinates = np.mgrid[0:size, 0:size]
    weave = (
        24.0 * np.sin(x_coordinates * np.pi / 5.0)
        + 18.0 * np.cos(y_coordinates * np.pi / 7.0)
    )
    illumination = np.linspace(0.55, 1.0, size, dtype=np.float32)[None, :]
    base_color = np.empty((size, size, 3), dtype=np.float32)
    base_color[:, :, 0] = 150.0 + weave
    base_color[:, :, 1] = 92.0 + weave * 0.55
    base_color[:, :, 2] = 72.0 + weave * 0.35
    base_color *= illumination[:, :, None]
    return np.clip(np.rint(base_color), 0.0, 255.0).astype(np.uint8)


def test_make_seamless_tiling_matches_opposing_boundaries() -> None:
    extractor = PBRTextureExtractor(max_texture_size=128)
    image = _synthetic_fabric(96)
    image[:, 0] = 0
    image[:, -1] = 255
    image[0, :] = 20
    image[-1, :] = 230

    seamless = extractor.make_seamless_tiling(image, overlap_ratio=0.15)

    assert seamless.shape == image.shape
    assert seamless.dtype == image.dtype
    horizontal_error = np.max(
        np.abs(seamless[:, 0].astype(np.int16) - seamless[:, -1].astype(np.int16))
    )
    vertical_error = np.max(
        np.abs(seamless[0, :].astype(np.int16) - seamless[-1, :].astype(np.int16))
    )
    assert horizontal_error <= 1
    assert vertical_error <= 1
    assert not np.array_equal(seamless, image)


@pytest.mark.parametrize("overlap_ratio", [0.0, -0.1, 0.5, 1.0, float("nan")])
def test_make_seamless_tiling_rejects_invalid_overlap(
    overlap_ratio: float,
) -> None:
    extractor = PBRTextureExtractor(max_texture_size=64)

    with pytest.raises(ValueError, match="overlap_ratio"):
        extractor.make_seamless_tiling(
            np.zeros((16, 16, 3), dtype=np.uint8), overlap_ratio
        )


def test_albedo_delighting_reduces_directional_luminance_variation() -> None:
    extractor = PBRTextureExtractor(max_texture_size=128)
    width = 128
    illumination = np.linspace(0.25, 1.0, width, dtype=np.float32)
    image = np.full((64, width, 3), 180.0, dtype=np.float32)
    image *= illumination[None, :, None]
    image = np.rint(image).astype(np.uint8)

    albedo = extractor.extract_albedo_delight(image)

    source_column_means = image.mean(axis=(0, 2))
    albedo_column_means = albedo.mean(axis=(0, 2))
    assert float(np.std(albedo_column_means)) < float(
        np.std(source_column_means)
    )
    assert albedo.shape == image.shape
    assert albedo.dtype == np.uint8


def test_pack_orm_texture_uses_gltf_channel_order() -> None:
    extractor = PBRTextureExtractor(max_texture_size=64)
    roughness = np.full((12, 18), 71, dtype=np.uint8)
    metallic = np.full((12, 18), 203, dtype=np.uint8)
    occlusion = np.full((12, 18), 149, dtype=np.uint8)

    orm = extractor.pack_orm_texture(roughness, metallic, occlusion)

    assert orm.shape == (12, 18, 3)
    np.testing.assert_array_equal(orm[:, :, 0], occlusion)
    np.testing.assert_array_equal(orm[:, :, 1], roughness)
    np.testing.assert_array_equal(orm[:, :, 2], metallic)


def test_pack_orm_texture_defaults_occlusion_to_white() -> None:
    extractor = PBRTextureExtractor(max_texture_size=64)
    roughness = np.full((10, 10), 80, dtype=np.uint8)
    metallic = np.zeros((10, 10), dtype=np.uint8)

    orm = extractor.pack_orm_texture(roughness, metallic)

    assert np.all(orm[:, :, 0] == 255)
    assert np.all(orm[:, :, 1] == 80)
    assert np.all(orm[:, :, 2] == 0)


def test_pack_orm_texture_rejects_dimension_and_channel_mismatches() -> None:
    extractor = PBRTextureExtractor(max_texture_size=64)
    roughness = np.zeros((8, 8), dtype=np.uint8)

    with pytest.raises(ValueError, match="matching dimensions"):
        extractor.pack_orm_texture(
            roughness, np.zeros((7, 8), dtype=np.uint8)
        )
    with pytest.raises(ValueError, match="single-channel"):
        extractor.pack_orm_texture(
            np.zeros((8, 8, 3), dtype=np.uint8),
            np.zeros((8, 8), dtype=np.uint8),
        )


def test_normal_map_vectors_are_normalized_with_positive_z() -> None:
    extractor = PBRTextureExtractor(max_texture_size=128)
    albedo = extractor.make_seamless_tiling(_synthetic_fabric(128))

    normal = extractor.generate_normal_map(albedo)

    assert normal.shape == albedo.shape
    assert normal.dtype == np.uint8
    decoded = normal.astype(np.float32) / 127.5 - 1.0
    lengths = np.linalg.norm(decoded, axis=2)
    assert float(np.mean(np.abs(lengths - 1.0))) < 0.015
    assert float(np.mean(normal[:, :, 2] >= 128)) > 0.999
    assert float(np.mean(normal[:, :, 2])) > 180.0


def test_missing_onnx_model_falls_back_offline(tmp_path: Path) -> None:
    missing_model = tmp_path / "depth-anything-v2-missing.onnx"
    extractor = PBRTextureExtractor(
        max_texture_size=96, onnx_model_path=str(missing_model)
    )

    result = extractor.process_material(_synthetic_fabric(48))

    assert result.metadata["normal_backend"] == "scharr_fallback"
    assert result.normal_map.shape == (96, 96, 3)


@pytest.mark.parametrize(
    "zone, expected_resolution",
    [("legs", 1024), ("Zone_Legs", 1024)],
)
def test_default_resolution_downsizes_legs(
    zone: str, expected_resolution: int
) -> None:
    extractor = PBRTextureExtractor()

    result = extractor.process_material(
        _synthetic_fabric(32), target_zone=zone
    )

    expected_shape = (expected_resolution, expected_resolution, 3)
    assert result.albedo_map.shape == expected_shape
    assert result.normal_map.shape == expected_shape
    assert result.orm_map.shape == expected_shape
    assert result.metadata["resolution_px"] == (
        expected_resolution,
        expected_resolution,
    )
    assert result.metadata["target_zone"] == "legs"


@pytest.mark.parametrize("zone", ["body", "cushion"])
def test_body_and_cushion_use_configured_maximum_resolution(zone: str) -> None:
    extractor = PBRTextureExtractor(max_texture_size=192)

    result = extractor.process_material(
        _synthetic_fabric(48), target_zone=zone
    )

    assert result.albedo_map.shape == (192, 192, 3)
    assert result.normal_map.shape == (192, 192, 3)
    assert result.orm_map.shape == (192, 192, 3)


def test_process_material_returns_frozen_read_only_result() -> None:
    extractor = PBRTextureExtractor(max_texture_size=96)

    result = extractor.process_material(
        _synthetic_fabric(48), material_category="fabric", target_zone="body"
    )

    assert isinstance(result, PBRMaterialResult)
    assert not result.albedo_map.flags.writeable
    assert not result.normal_map.flags.writeable
    assert not result.orm_map.flags.writeable
    assert result.metadata["material_category"] == "fabric"
    assert result.metadata["channel_mapping"]["orm"] == {
        "R": "occlusion",
        "G": "roughness",
        "B": "metallic",
    }
    assert result.metadata["payload_budget"]["max_encoded_bytes"] == 5_000_000
    with pytest.raises(FrozenInstanceError):
        result.normal_map = np.zeros((1, 1, 3), dtype=np.uint8)


def test_pillow_rgb_file_is_loaded_without_red_blue_channel_swap(
    tmp_path: Path,
) -> None:
    rgb_image = np.zeros((32, 32, 3), dtype=np.uint8)
    rgb_image[:, :, 0] = 220
    rgb_image[:, :, 1] = 60
    rgb_image[:, :, 2] = 15
    image_path = tmp_path / "red-material-sample.png"
    Image.fromarray(rgb_image).save(str(image_path))
    extractor = PBRTextureExtractor(max_texture_size=64)

    result = extractor.process_material(image_path)

    channel_means = result.albedo_map.mean(axis=(0, 1))
    assert channel_means[0] > channel_means[2] * 4.0
    assert result.metadata["source_resolution"] == {"width": 32, "height": 32}


def test_jfif_bytes_are_normalized_to_rgb_before_pbr_processing() -> None:
    image = Image.new("RGB", (30, 18), (210, 70, 22))
    encoded = io.BytesIO()
    image.save(encoded, format="JPEG", quality=92)
    image.close()
    jfif_bytes = encoded.getvalue()
    assert b"JFIF" in jfif_bytes[:32]
    extractor = PBRTextureExtractor(max_texture_size=64)

    result = extractor.process_material(jfif_bytes)

    assert result.albedo_map.shape == (64, 64, 3)
    assert result.normal_map.shape == (64, 64, 3)
    assert result.orm_map.shape == (64, 64, 3)
    assert result.metadata["source_resolution"] == {
        "width": 30,
        "height": 18,
    }


def test_corrupt_encoded_bytes_raise_controlled_decode_error() -> None:
    extractor = PBRTextureExtractor(max_texture_size=64)
    corrupt_jfif = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"corrupt"

    with pytest.raises(ValueError, match="not a decodable"):
        extractor.process_material(corrupt_jfif)


def test_metal_category_sets_metallic_channel() -> None:
    extractor = PBRTextureExtractor(max_texture_size=64)

    result = extractor.process_material(
        _synthetic_fabric(32), material_category="metal"
    )

    assert np.all(result.orm_map[:, :, 2] == 255)


@pytest.mark.parametrize("zone", ["", "unknown", "armrest"])
def test_process_material_rejects_unknown_target_zone(zone: str) -> None:
    extractor = PBRTextureExtractor(max_texture_size=64)

    with pytest.raises(ValueError, match="target_zone"):
        extractor.process_material(_synthetic_fabric(16), target_zone=zone)


def test_max_texture_size_cannot_exceed_web_budget_limit() -> None:
    with pytest.raises(ValueError, match="cannot exceed"):
        PBRTextureExtractor(max_texture_size=4096)
