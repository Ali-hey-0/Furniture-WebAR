"""Exact metric scaling and ground-alignment tests."""

import io
from typing import Tuple

import numpy as np
import pytest
import trimesh

from app.services.fallback_geometry import build_fallback_sofa_glb
from app.services.geometry.scale_calibrator import (
    ScaleCalibrator,
    ScaleCalibrationError,
)
from app.services.geometry_service import extract_glb_bounds


def test_operator_dimensions_produce_exact_metric_glb() -> None:
    calibrator = ScaleCalibrator()

    result = calibrator.calibrate(
        build_fallback_sofa_glb(),
        length_cm=220.0,
        width_cm=128.0,
        height_cm=94.0,
    )

    assert result.calibrated_dimensions.length_m == pytest.approx(
        2.20, rel=0.01
    )
    assert result.calibrated_dimensions.width_m == pytest.approx(
        1.28, rel=0.01
    )
    assert result.calibrated_dimensions.height_m == pytest.approx(
        0.94, rel=0.01
    )
    assert result.transformation_matrix.shape == (4, 4)
    assert result.ground_axis == "Y"


def test_calibrated_origin_is_bottom_center_in_gltf_and_trimesh() -> None:
    result = ScaleCalibrator().calibrate(
        build_fallback_sofa_glb(),
        length_cm=220.0,
        width_cm=128.0,
        height_cm=94.0,
    )

    bounds = extract_glb_bounds(result.glb_bytes)
    assert bounds.minimum_m[0] == pytest.approx(-1.10, abs=1.0e-6)
    assert bounds.maximum_m[0] == pytest.approx(1.10, abs=1.0e-6)
    assert bounds.minimum_m[1] == pytest.approx(0.0, abs=1.0e-6)
    assert bounds.minimum_m[2] == pytest.approx(-0.64, abs=1.0e-6)
    assert bounds.maximum_m[2] == pytest.approx(0.64, abs=1.0e-6)

    scene = trimesh.load(
        file_obj=io.BytesIO(result.glb_bytes),
        file_type="glb",
        force="scene",
        process=False,
    )
    trimesh_bounds = np.asarray(scene.bounds, dtype=np.float64)
    # This GLB remains in the WebAR/glTF Y-up convention when loaded as a
    # scene; Blender's imported representation uses Z-up internally.
    assert trimesh_bounds[0, 1] == pytest.approx(0.0, abs=1.0e-6)


@pytest.mark.parametrize(
    "dimensions",
    [
        (0.0, 128.0, 94.0),
        (220.0, -1.0, 94.0),
        (220.0, 128.0, float("nan")),
    ],
)
def test_invalid_operator_dimensions_are_rejected(
    dimensions: Tuple[float, float, float],
) -> None:
    with pytest.raises(ScaleCalibrationError):
        ScaleCalibrator().calibrate(
            build_fallback_sofa_glb(),
            length_cm=dimensions[0],
            width_cm=dimensions[1],
            height_cm=dimensions[2],
        )
