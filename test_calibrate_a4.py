"""Synthetic tests for the planar A4 calibration pipeline."""

from pathlib import Path
from typing import Tuple

import cv2
import numpy as np
import pytest

from calibrate_a4 import A4Calibrator, CalibrationResult


def _build_synthetic_scene() -> Tuple[
    np.ndarray, np.ndarray, np.ndarray, np.ndarray
]:
    physical_a4 = np.array(
        [[0.0, 0.0], [21.0, 0.0], [21.0, 29.7], [0.0, 29.7]],
        dtype=np.float32,
    )
    image_a4 = np.array(
        [[260.0, 110.0], [610.0, 145.0], [680.0, 610.0], [185.0, 570.0]],
        dtype=np.float32,
    )
    physical_to_image = cv2.getPerspectiveTransform(physical_a4, image_a4)

    image = np.full((720, 960, 3), 30, dtype=np.uint8)
    cv2.fillConvexPoly(
        image, np.rint(image_a4).astype(np.int32), (245, 245, 245)
    )
    cv2.polylines(
        image,
        [np.rint(image_a4).astype(np.int32)],
        True,
        (255, 255, 255),
        3,
        cv2.LINE_AA,
    )
    return image, physical_a4, image_a4, physical_to_image


def _project_points(points: np.ndarray, homography: np.ndarray) -> np.ndarray:
    return cv2.perspectiveTransform(
        np.asarray(points, dtype=np.float32).reshape(1, -1, 2), homography
    ).reshape(-1, 2)


def test_order_corners_returns_tl_tr_br_bl() -> None:
    expected = np.array(
        [[120.0, 80.0], [500.0, 105.0], [540.0, 430.0], [90.0, 400.0]],
        dtype=np.float32,
    )
    shuffled = expected[[2, 0, 3, 1]]

    ordered = A4Calibrator.order_corners(shuffled)

    np.testing.assert_allclose(ordered, expected, atol=1.0e-6)


def test_detect_a4_corners_in_synthetic_image() -> None:
    image, _, expected_corners, _ = _build_synthetic_scene()
    calibrator = A4Calibrator()

    detected = calibrator.detect_a4_corners(image)

    assert detected is not None
    np.testing.assert_allclose(detected, expected_corners, atol=5.0)


def test_homography_inversion_and_transform_accuracy_below_one_percent() -> None:
    _, _, image_a4, physical_to_image = _build_synthetic_scene()
    calibrator = A4Calibrator()
    image_to_physical = calibrator.compute_homography(image_a4)
    sample_physical_points = np.array(
        [[2.0, 3.0], [10.5, 14.85], [19.0, 26.0], [5.5, 24.0]],
        dtype=np.float32,
    )
    sample_image_points = _project_points(
        sample_physical_points, physical_to_image
    )

    recovered_points = _project_points(sample_image_points, image_to_physical)
    absolute_errors = np.linalg.norm(
        recovered_points - sample_physical_points, axis=1
    )
    relative_error = float(np.max(absolute_errors)) / 29.7

    assert relative_error < 0.01
    identity = np.matmul(image_to_physical, physical_to_image)
    identity = identity / identity[2, 2]
    np.testing.assert_allclose(identity, np.eye(3), atol=1.0e-5)


def test_calculate_floor_dimensions_from_known_metric_rectangle() -> None:
    _, _, image_a4, physical_to_image = _build_synthetic_scene()
    calibrator = A4Calibrator()
    image_to_physical = calibrator.compute_homography(image_a4)
    physical_roi = np.array(
        [[-20.0, -10.0], [100.0, -10.0], [100.0, 70.0], [-20.0, 70.0]],
        dtype=np.float32,
    )
    image_roi = _project_points(physical_roi, physical_to_image)

    length_cm, width_cm = calibrator.calculate_floor_dimensions(
        image_roi, image_to_physical
    )

    assert length_cm == pytest.approx(120.0, rel=0.01)
    assert width_cm == pytest.approx(80.0, rel=0.01)


def test_calibrate_from_image_returns_complete_immutable_result() -> None:
    image, _, image_a4, physical_to_image = _build_synthetic_scene()
    calibrator = A4Calibrator()
    physical_roi = np.array(
        [[0.0, 0.0], [80.0, 0.0], [80.0, 40.0], [0.0, 40.0]],
        dtype=np.float32,
    )
    image_roi = _project_points(physical_roi, physical_to_image)

    result = calibrator.calibrate_from_image(
        image,
        manual_a4_corners=image_a4,
        target_roi_corners=image_roi,
        mesh_raw_length=2.0,
    )

    assert isinstance(result, CalibrationResult)
    assert result.floor_length_cm == pytest.approx(80.0, rel=0.01)
    assert result.floor_width_cm == pytest.approx(40.0, rel=0.01)
    assert result.uniform_scale_factor == pytest.approx(40.0, rel=0.01)
    assert result.homography_matrix.shape == (3, 3)
    assert result.warped_bev_image.size > 0
    assert result.warped_bev_image.shape[0] > 1
    assert result.warped_bev_image.shape[1] > 1
    assert not result.homography_matrix.flags.writeable
    assert not result.warped_bev_image.flags.writeable


def test_calibrate_defaults_to_a4_as_qa_roi() -> None:
    image, _, image_a4, _ = _build_synthetic_scene()
    calibrator = A4Calibrator()

    result = calibrator.calibrate_from_image(
        image, manual_a4_corners=image_a4
    )

    assert result.floor_length_cm == pytest.approx(21.0, rel=0.001)
    assert result.floor_width_cm == pytest.approx(29.7, rel=0.001)
    assert result.uniform_scale_factor is None


def test_calibrate_uses_automatic_detection_when_manual_corners_are_absent() -> None:
    image, _, _, _ = _build_synthetic_scene()
    calibrator = A4Calibrator()

    result = calibrator.calibrate_from_image(image)

    assert result.floor_length_cm == pytest.approx(21.0, rel=0.001)
    assert result.floor_width_cm == pytest.approx(29.7, rel=0.001)


@pytest.mark.parametrize(
    "invalid_points",
    [
        np.zeros((0, 2), dtype=np.float32),
        np.zeros((4, 3), dtype=np.float32),
        np.array(
            [[0.0, 0.0], [1.0, 1.0], [2.0, 2.0], [3.0, 3.0]],
            dtype=np.float32,
        ),
        np.array(
            [[0.0, 0.0], [10.0, 0.0], [5.0, 2.0], [0.0, 10.0]],
            dtype=np.float32,
        ),
    ],
)
def test_compute_homography_rejects_invalid_or_non_planar_coordinate_sets(
    invalid_points: np.ndarray,
) -> None:
    calibrator = A4Calibrator()

    with pytest.raises(ValueError):
        calibrator.compute_homography(invalid_points)


def test_calculate_floor_dimensions_rejects_rank_deficient_homography() -> None:
    calibrator = A4Calibrator()
    valid_roi = np.array(
        [[0.0, 0.0], [10.0, 0.0], [10.0, 5.0], [0.0, 5.0]],
        dtype=np.float32,
    )
    rank_deficient = np.zeros((3, 3), dtype=np.float64)

    with pytest.raises(ValueError, match="rank must be 3"):
        calibrator.calculate_floor_dimensions(valid_roi, rank_deficient)


def test_calculate_floor_dimensions_rejects_ill_conditioned_homography() -> None:
    calibrator = A4Calibrator()
    valid_roi = np.array(
        [[0.0, 0.0], [10.0, 0.0], [10.0, 5.0], [0.0, 5.0]],
        dtype=np.float32,
    )
    ill_conditioned = np.diag([1.0e-13, 1.0, 1.0]).astype(np.float64)

    with pytest.raises(ValueError, match="ill-conditioned"):
        calibrator.calculate_floor_dimensions(valid_roi, ill_conditioned)


def test_non_coplanar_like_roi_projection_is_rejected() -> None:
    _, _, image_a4, physical_to_image = _build_synthetic_scene()
    calibrator = A4Calibrator()
    image_to_physical = calibrator.compute_homography(image_a4)
    inconsistent_metric_roi = np.array(
        [[0.0, 0.0], [100.0, 0.0], [100.0, 60.0], [0.0, 20.0]],
        dtype=np.float32,
    )
    inconsistent_image_roi = _project_points(
        inconsistent_metric_roi, physical_to_image
    )

    with pytest.raises(ValueError, match="may not be coplanar"):
        calibrator.calculate_floor_dimensions(
            inconsistent_image_roi, image_to_physical
        )


@pytest.mark.parametrize("mesh_raw_length", [0.0, -1.0, float("nan")])
def test_uniform_scale_rejects_invalid_mesh_length(
    mesh_raw_length: float,
) -> None:
    calibrator = A4Calibrator()

    with pytest.raises(ValueError, match="mesh_raw_length"):
        calibrator.compute_uniform_scale_guard(200.0, mesh_raw_length)


def test_uniform_scale_rejects_extreme_value() -> None:
    calibrator = A4Calibrator()

    with pytest.raises(ValueError, match="outside sanity bounds"):
        calibrator.compute_uniform_scale_guard(200.0, 1.0e-8)


def test_detection_rejects_empty_image() -> None:
    calibrator = A4Calibrator()

    with pytest.raises(ValueError, match="must not be empty"):
        calibrator.detect_a4_corners(np.empty((0, 0), dtype=np.uint8))


def test_calibration_rejects_missing_image_path(tmp_path: Path) -> None:
    calibrator = A4Calibrator()

    with pytest.raises(FileNotFoundError):
        calibrator.calibrate_from_image(
            str(tmp_path) + "/missing-calibration-image.png"
        )
