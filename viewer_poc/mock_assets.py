"""Generate deterministic procedural PBR textures for the viewer PoC."""

import argparse
import logging
import math
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image


LOGGER = logging.getLogger(__name__)

ASSET_PRESETS = {
    "fabric_blue": {
        "base_color": (58, 103, 132),
        "roughness": 218,
        "metallic": 0,
        "pattern": "weave",
    },
    "fabric_warm": {
        "base_color": (151, 86, 62),
        "roughness": 204,
        "metallic": 0,
        "pattern": "weave",
    },
    "wood_oak": {
        "base_color": (126, 78, 38),
        "roughness": 154,
        "metallic": 0,
        "pattern": "grain",
    },
}


def _validate_size(size: int) -> int:
    if isinstance(size, bool) or not isinstance(size, (int, np.integer)):
        raise ValueError("size must be an integer")
    numeric_size = int(size)
    if numeric_size < 8 or numeric_size > 2048:
        raise ValueError("size must be between 8 and 2048 pixels")
    return numeric_size


def _pattern_field(size: int, pattern: str) -> np.ndarray:
    y_coordinates, x_coordinates = np.mgrid[0:size, 0:size].astype(np.float32)
    phase_x = x_coordinates * (2.0 * math.pi / float(size))
    phase_y = y_coordinates * (2.0 * math.pi / float(size))
    if pattern == "weave":
        field = (
            np.sin(phase_x * 18.0) * 0.55
            + np.cos(phase_y * 22.0) * 0.45
            + np.sin((phase_x + phase_y) * 9.0) * 0.16
        )
    elif pattern == "grain":
        field = (
            np.sin(phase_x * 7.0 + np.sin(phase_y * 2.0) * 1.8) * 0.72
            + np.sin(phase_x * 19.0 + phase_y * 0.8) * 0.22
        )
    else:
        raise ValueError("unsupported procedural pattern: {0}".format(pattern))
    maximum = float(np.max(np.abs(field)))
    if maximum <= 1.0e-8:
        return np.zeros((size, size), dtype=np.float32)
    return (field / maximum).astype(np.float32)


def _make_albedo(
    size: int, base_color: Tuple[int, int, int], pattern: np.ndarray
) -> np.ndarray:
    base = np.asarray(base_color, dtype=np.float32).reshape(1, 1, 3)
    color_variation = pattern[:, :, np.newaxis] * np.array(
        [23.0, 18.0, 14.0], dtype=np.float32
    )
    albedo = base + color_variation
    return np.clip(np.rint(albedo), 0.0, 255.0).astype(np.uint8)


def _make_normal(pattern: np.ndarray) -> np.ndarray:
    gradient_y, gradient_x = np.gradient(pattern)
    normal_x = -gradient_x * 2.2
    normal_y = -gradient_y * 2.2
    normal_z = np.ones(pattern.shape, dtype=np.float32)
    length = np.sqrt(
        normal_x * normal_x + normal_y * normal_y + normal_z * normal_z
    )
    normal_x /= length
    normal_y /= length
    normal_z /= length
    normal = np.stack((normal_x, normal_y, normal_z), axis=2)
    return np.clip(
        np.rint((normal * 0.5 + 0.5) * 255.0), 0.0, 255.0
    ).astype(np.uint8)


def _make_orm(
    pattern: np.ndarray, base_roughness: int, metallic_value: int
) -> np.ndarray:
    occlusion = np.clip(
        np.rint(238.0 - np.maximum(-pattern, 0.0) * 34.0), 0.0, 255.0
    ).astype(np.uint8)
    roughness = np.clip(
        np.rint(float(base_roughness) + np.abs(pattern) * 18.0), 0.0, 255.0
    ).astype(np.uint8)
    metallic = np.full(pattern.shape, metallic_value, dtype=np.uint8)
    return np.stack((occlusion, roughness, metallic), axis=2)


def generate_mock_assets(
    output_dir: Optional[Path] = None, size: int = 256
) -> List[Path]:
    """Generate albedo, tangent normal, and glTF ORM PNGs for every preset."""

    texture_size = _validate_size(size)
    destination = (
        Path(output_dir)
        if output_dir is not None
        else Path(__file__).resolve().parent / "assets"
    )
    destination.mkdir(parents=True, exist_ok=True)

    generated_files = []  # type: List[Path]
    for preset_name, configuration in ASSET_PRESETS.items():
        pattern = _pattern_field(texture_size, str(configuration["pattern"]))
        albedo = _make_albedo(
            texture_size,
            tuple(configuration["base_color"]),
            pattern,
        )
        normal = _make_normal(pattern)
        orm = _make_orm(
            pattern,
            int(configuration["roughness"]),
            int(configuration["metallic"]),
        )
        textures = {
            "albedo": albedo,
            "normal": normal,
            "orm": orm,
        }  # type: Dict[str, np.ndarray]
        for map_name, texture in textures.items():
            output_path = destination / "{0}_{1}.png".format(
                preset_name, map_name
            )
            Image.fromarray(texture).save(str(output_path), optimize=True)
            generated_files.append(output_path)

    LOGGER.info(
        "Procedural viewer assets generated",
        extra={
            "event": "mock_viewer_assets_generated",
            "output_directory": str(destination),
            "texture_size": texture_size,
            "file_count": len(generated_files),
        },
    )
    return generated_files


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate deterministic PBR textures for the Three.js viewer PoC."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Asset output directory (defaults to viewer_poc/assets).",
    )
    parser.add_argument(
        "--size",
        type=int,
        default=256,
        help="Square texture resolution between 8 and 2048.",
    )
    arguments = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    generate_mock_assets(arguments.output_dir, arguments.size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
