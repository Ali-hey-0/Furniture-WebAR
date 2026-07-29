"""Planar A4-based metric calibration for floor-plane measurements.

This module deliberately performs only two-dimensional projective calibration.
It does not estimate height or any other out-of-plane dimension.
"""

import logging
import math
import os
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Optional, Tuple, Union

import cv2
import numpy as np


LOGGER = logging.getLogger(__name__)

ImageInput = Union[str, os.PathLike, np.ndarray]


@dataclass(frozen=True)
class CalibrationResult:
    """Immutable result returned by :meth:`A4Calibrator.calibrate_from_image`.

    Array values are copied and marked read-only so a caller cannot silently
    mutate calibration output shared with another pipeline stage.
    """

    homography_matrix: np.ndarray
    floor_length_cm: float
    floor_width_cm: float
    uniform_scale_factor: Optional[float]
    warped_bev_image: np.ndarray

    def __post_init__(self) -> None:
        homography = np.array(self.homography_matrix, dtype=np.float64, copy=True)
        warped_image = np.array(self.warped_bev_image, copy=True)
        homography.setflags(write=False)
        warped_image.setflags(write=False)
        object.__setattr__(self, "homography_matrix", homography)
        object.__setattr__(self, "warped_bev_image", warped_image)


class A4Calibrator:
    """Calibrate floor-plane pixels to physical centimetres using an A4 sheet."""

    EXPECTED_CORNER_COUNT = 4
    MIN_CONTOUR_AREA_FRACTION = 0.01
    MAX_CONTOUR_AREA_FRACTION = 0.95
    ASPECT_RATIO_RELATIVE_TOLERANCE = 0.30
    MAX_HOMOGRAPHY_CONDITION_NUMBER = 1.0e12
    MAX_OPPOSITE_SIDE_RELATIVE_ERROR = 0.20
    MAX_RIGHT_ANGLE_COSINE = 0.30
    MIN_UNIFORM_SCALE = 1.0e-6
    MAX_UNIFORM_SCALE = 1.0e6
    BEV_PIXELS_PER_CM = 10.0
    MAX_BEV_DIMENSION_PX = 4096

    def __init__(
        self,
        real_a4_width_cm: float = 21.0,
        real_a4_height_cm: float = 29.7,
    ) -> None:
        self.real_a4_width_cm = self._validate_positive_finite(
            real_a4_width_cm, "real_a4_width_cm"
        )
        self.real_a4_height_cm = self._validate_positive_finite(
            real_a4_height_cm, "real_a4_height_cm"
        )
        self._expected_aspect_ratio = max(
            self.real_a4_width_cm, self.real_a4_height_cm
        ) / min(self.real_a4_width_cm, self.real_a4_height_cm)

    @staticmethod
    def _validate_positive_finite(value: float, name: str) -> float:
        try:
            numeric_value = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("{0} must be a finite positive number".format(name)) from exc
        if not math.isfinite(numeric_value) or numeric_value <= 0.0:
            raise ValueError("{0} must be a finite positive number".format(name))
        return numeric_value

    @staticmethod
    def _coerce_quad(points: np.ndarray, name: str) -> np.ndarray:
        try:
            quad = np.asarray(points, dtype=np.float64)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "{0} must contain four numeric 2D points".format(name)
            ) from exc

        if quad.shape != (4, 2):
            raise ValueError(
                "{0} must have shape (4, 2); received {1}".format(name, quad.shape)
            )
        if not np.all(np.isfinite(quad)):
            raise ValueError("{0} contains NaN or infinite coordinates".format(name))

        pairwise_distances = []
        for first_index, second_index in combinations(range(4), 2):
            pairwise_distances.append(
                float(np.linalg.norm(quad[first_index] - quad[second_index]))
            )
        span = max(float(np.ptp(quad[:, 0])), float(np.ptp(quad[:, 1])), 1.0)
        distance_tolerance = span * 1.0e-8
        if min(pairwise_distances) <= distance_tolerance:
            raise ValueError("{0} contains duplicate or indistinct points".format(name))

        triangle_area_tolerance = span * span * 1.0e-10
        for indices in combinations(range(4), 3):
            first, second, third = quad[list(indices)]
            twice_triangle_area = abs(
                float(np.cross(second - first, third - first))
            )
            if twice_triangle_area <= triangle_area_tolerance:
                raise ValueError(
                    "{0} is degenerate: three or more points are collinear".format(name)
                )

        hull = cv2.convexHull(quad.astype(np.float32))
        if hull is None or len(hull) != 4:
            raise ValueError(
                "{0} must define a convex quadrilateral".format(name)
            )
        return quad

    @classmethod
    def order_corners(cls, points: np.ndarray) -> np.ndarray:
        """Return corners in top-left, top-right, bottom-right, bottom-left order."""

        quad = cls._coerce_quad(points, "points")
        centroid = np.mean(quad, axis=0)
        angles = np.arctan2(quad[:, 1] - centroid[1], quad[:, 0] - centroid[0])
        ordered = quad[np.argsort(angles)]

        # Start with the visually upper-left point. The secondary terms make
        # symmetric/rotated cases deterministic.
        corner_scores = ordered[:, 0] + ordered[:, 1]
        minimum_score = float(np.min(corner_scores))
        candidates = np.flatnonzero(
            np.isclose(corner_scores, minimum_score, rtol=0.0, atol=1.0e-9)
        )
        if len(candidates) > 1:
            candidate_points = ordered[candidates]
            local_index = int(
                np.lexsort((candidate_points[:, 0], candidate_points[:, 1]))[0]
            )
            start_index = int(candidates[local_index])
        else:
            start_index = int(candidates[0])
        ordered = np.roll(ordered, -start_index, axis=0)

        # Ensure the second point proceeds toward the visual right, not left.
        if ordered[1, 0] < ordered[-1, 0]:
            ordered = np.concatenate((ordered[:1], ordered[:0:-1]), axis=0)

        ordered_contour = ordered.astype(np.float32).reshape(-1, 1, 2)
        if not cv2.isContourConvex(ordered_contour):
            raise ValueError("points do not form a convex ordered quadrilateral")
        polygon_area = abs(float(cv2.contourArea(ordered_contour)))
        if polygon_area <= 1.0e-8:
            raise ValueError("points form a zero-area quadrilateral")
        return ordered.astype(np.float32)

    @staticmethod
    def _validate_image(image: np.ndarray) -> np.ndarray:
        if not isinstance(image, np.ndarray):
            raise TypeError("image must be a NumPy array")
        if image.size == 0:
            raise ValueError("image must not be empty")
        if image.ndim not in (2, 3):
            raise ValueError("image must be a 2D grayscale or 3D color array")
        if image.ndim == 3 and image.shape[2] not in (1, 3, 4):
            raise ValueError("color image must have 1, 3, or 4 channels")
        if not np.issubdtype(image.dtype, np.number):
            raise ValueError("image must have a numeric dtype")
        if np.issubdtype(image.dtype, np.floating) and not np.all(np.isfinite(image)):
            raise ValueError("image contains NaN or infinite values")
        return np.ascontiguousarray(image)

    @classmethod
    def _to_uint8_grayscale(cls, image: np.ndarray) -> np.ndarray:
        validated_image = cls._validate_image(image)
        if validated_image.ndim == 2:
            grayscale = validated_image
        elif validated_image.shape[2] == 1:
            grayscale = validated_image[:, :, 0]
        elif validated_image.shape[2] == 3:
            grayscale = cv2.cvtColor(validated_image, cv2.COLOR_BGR2GRAY)
        else:
            grayscale = cv2.cvtColor(validated_image, cv2.COLOR_BGRA2GRAY)

        if grayscale.dtype == np.uint8:
            return grayscale
        minimum = float(np.min(grayscale))
        maximum = float(np.max(grayscale))
        if math.isclose(minimum, maximum):
            return np.zeros(grayscale.shape, dtype=np.uint8)
        normalized = cv2.normalize(
            grayscale, None, 0, 255, cv2.NORM_MINMAX, dtype=cv2.CV_8U
        )
        return np.asarray(normalized, dtype=np.uint8)

    @staticmethod
    def _quad_side_lengths(ordered_corners: np.ndarray) -> Tuple[float, float]:
        top = float(np.linalg.norm(ordered_corners[1] - ordered_corners[0]))
        right = float(np.linalg.norm(ordered_corners[2] - ordered_corners[1]))
        bottom = float(np.linalg.norm(ordered_corners[2] - ordered_corners[3]))
        left = float(np.linalg.norm(ordered_corners[3] - ordered_corners[0]))
        return (top + bottom) * 0.5, (left + right) * 0.5

    def detect_a4_corners(self, image: np.ndarray) -> Optional[np.ndarray]:
        """Detect an A4-like quadrilateral in an image.

        Detection combines edges with both Otsu polarities, then scores convex
        four-vertex contours by area and closeness to the A-series aspect ratio.
        Strong projective foreshortening can make automatic aspect validation
        ambiguous; callers can provide manual corners to ``calibrate_from_image``
        when this method returns ``None``.
        """

        grayscale = self._to_uint8_grayscale(image)
        image_height, image_width = grayscale.shape
        image_area = float(image_height * image_width)
        if image_area <= 0.0:
            raise ValueError("image dimensions must be non-zero")

        blurred = cv2.GaussianBlur(grayscale, (5, 5), 0)
        median_intensity = float(np.median(blurred))
        lower_canny = int(max(0.0, 0.66 * median_intensity))
        upper_canny = int(min(255.0, max(50.0, 1.33 * median_intensity)))
        edges = cv2.Canny(blurred, lower_canny, upper_canny)
        edges = cv2.morphologyEx(
            edges, cv2.MORPH_CLOSE, np.ones((5, 5), dtype=np.uint8)
        )
        _, otsu = cv2.threshold(
            blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
        )
        binary_images = (edges, otsu, cv2.bitwise_not(otsu))

        best_corners = None
        best_score = -1.0
        for binary_image in binary_images:
            contours, _ = cv2.findContours(
                binary_image, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE
            )
            for contour in contours:
                contour_area = abs(float(cv2.contourArea(contour)))
                area_fraction = contour_area / image_area
                if (
                    area_fraction < self.MIN_CONTOUR_AREA_FRACTION
                    or area_fraction > self.MAX_CONTOUR_AREA_FRACTION
                ):
                    continue

                perimeter = float(cv2.arcLength(contour, True))
                if perimeter <= 0.0:
                    continue

                approximation = None
                for epsilon_fraction in (0.01, 0.02, 0.03, 0.04):
                    candidate = cv2.approxPolyDP(
                        contour, epsilon_fraction * perimeter, True
                    )
                    if len(candidate) == self.EXPECTED_CORNER_COUNT:
                        approximation = candidate
                        break
                if approximation is None or not cv2.isContourConvex(approximation):
                    continue

                try:
                    ordered = self.order_corners(approximation.reshape(4, 2))
                except ValueError:
                    continue
                first_axis, second_axis = self._quad_side_lengths(ordered)
                shorter_axis = min(first_axis, second_axis)
                if shorter_axis <= 0.0:
                    continue
                observed_ratio = max(first_axis, second_axis) / shorter_axis
                relative_ratio_error = abs(
                    observed_ratio - self._expected_aspect_ratio
                ) / self._expected_aspect_ratio
                if relative_ratio_error > self.ASPECT_RATIO_RELATIVE_TOLERANCE:
                    continue

                aspect_score = 1.0 - (
                    relative_ratio_error / self.ASPECT_RATIO_RELATIVE_TOLERANCE
                )
                score = contour_area * (0.5 + 0.5 * aspect_score)
                if score > best_score:
                    best_score = score
                    best_corners = ordered

        if best_corners is None:
            LOGGER.warning(
                "A4 corner detection failed",
                extra={
                    "event": "a4_detection_failed",
                    "image_width": image_width,
                    "image_height": image_height,
                },
            )
            return None

        LOGGER.info(
            "A4 corners detected",
            extra={
                "event": "a4_detected",
                "image_width": image_width,
                "image_height": image_height,
                "candidate_score": best_score,
            },
        )
        return best_corners

    @classmethod
    def _validate_homography(cls, homography: np.ndarray) -> np.ndarray:
        try:
            matrix = np.asarray(homography, dtype=np.float64)
        except (TypeError, ValueError) as exc:
            raise ValueError("homography must be a numeric 3x3 matrix") from exc
        if matrix.shape != (3, 3):
            raise ValueError(
                "homography must have shape (3, 3); received {0}".format(matrix.shape)
            )
        if not np.all(np.isfinite(matrix)):
            raise ValueError("homography contains NaN or infinite values")
        if int(np.linalg.matrix_rank(matrix)) != 3:
            raise ValueError("homography matrix rank must be 3")
        condition_number = float(np.linalg.cond(matrix))
        if (
            not math.isfinite(condition_number)
            or condition_number > cls.MAX_HOMOGRAPHY_CONDITION_NUMBER
        ):
            raise ValueError(
                "homography is ill-conditioned (condition number {0:.6g})".format(
                    condition_number
                )
            )
        return matrix

    def compute_homography(self, image_corners: np.ndarray) -> np.ndarray:
        """Compute a 3x3 mapping from image pixels to A4 centimetres."""

        ordered_corners = self.order_corners(image_corners)
        physical_corners = np.array(
            [
                [0.0, 0.0],
                [self.real_a4_width_cm, 0.0],
                [self.real_a4_width_cm, self.real_a4_height_cm],
                [0.0, self.real_a4_height_cm],
            ],
            dtype=np.float32,
        )
        homography = cv2.getPerspectiveTransform(ordered_corners, physical_corners)
        homography = self._validate_homography(homography)

        projected = cv2.perspectiveTransform(
            ordered_corners.reshape(1, 4, 2), homography
        ).reshape(4, 2)
        reprojection_error = float(
            np.max(np.linalg.norm(projected - physical_corners, axis=1))
        )
        if not math.isfinite(reprojection_error) or reprojection_error > 1.0e-4:
            raise ValueError(
                "homography reprojection validation failed with error {0:.6g} cm".format(
                    reprojection_error
                )
            )

        if abs(float(homography[2, 2])) > np.finfo(np.float64).eps:
            homography = homography / float(homography[2, 2])
        else:
            homography = homography / float(np.linalg.norm(homography))

        LOGGER.info(
            "Pixel-to-centimetre homography computed",
            extra={
                "event": "homography_computed",
                "condition_number": float(np.linalg.cond(homography)),
                "reprojection_error_cm": reprojection_error,
            },
        )
        return homography

    @classmethod
    def _validate_transformed_rectangle(
        cls, transformed_corners: np.ndarray
    ) -> None:
        edges = np.roll(transformed_corners, -1, axis=0) - transformed_corners
        lengths = np.linalg.norm(edges, axis=1)
        if not np.all(np.isfinite(lengths)) or float(np.min(lengths)) <= 1.0e-8:
            raise ValueError("transformed ROI contains a zero-length side")

        horizontal_average = float((lengths[0] + lengths[2]) * 0.5)
        vertical_average = float((lengths[1] + lengths[3]) * 0.5)
        horizontal_error = abs(float(lengths[0] - lengths[2])) / horizontal_average
        vertical_error = abs(float(lengths[1] - lengths[3])) / vertical_average
        if (
            horizontal_error > cls.MAX_OPPOSITE_SIDE_RELATIVE_ERROR
            or vertical_error > cls.MAX_OPPOSITE_SIDE_RELATIVE_ERROR
        ):
            raise ValueError(
                "transformed ROI has inconsistent opposite sides; points may not "
                "be coplanar with the A4 reference"
            )

        for edge_index in range(4):
            first_edge = edges[edge_index]
            second_edge = edges[(edge_index + 1) % 4]
            cosine = abs(
                float(np.dot(first_edge, second_edge))
                / float(lengths[edge_index] * lengths[(edge_index + 1) % 4])
            )
            if cosine > cls.MAX_RIGHT_ANGLE_COSINE:
                raise ValueError(
                    "transformed ROI is not rectangular; points may not be "
                    "coplanar with the A4 reference"
                )

    def calculate_floor_dimensions(
        self, roi_corners_px: np.ndarray, homography: np.ndarray
    ) -> Tuple[float, float]:
        """Measure an ordered rectangular floor ROI in centimetres.

        The returned length follows the ROI's top/bottom axis and width follows
        its left/right axis. A four-point 2D homography cannot prove 3D
        coplanarity by itself; rectangularity checks catch common bad selections.
        """

        ordered_roi = self.order_corners(roi_corners_px)
        validated_homography = self._validate_homography(homography)
        transformed = cv2.perspectiveTransform(
            ordered_roi.reshape(1, 4, 2), validated_homography
        ).reshape(4, 2)
        if not np.all(np.isfinite(transformed)):
            raise ValueError("ROI transformation produced non-finite coordinates")

        self._validate_transformed_rectangle(transformed)
        first_axis, second_axis = self._quad_side_lengths(transformed)
        if first_axis <= 0.0 or second_axis <= 0.0:
            raise ValueError("calculated floor dimensions must be positive")

        LOGGER.info(
            "Floor dimensions calculated",
            extra={
                "event": "floor_dimensions_calculated",
                "floor_length_cm": first_axis,
                "floor_width_cm": second_axis,
            },
        )
        return float(first_axis), float(second_axis)

    def compute_uniform_scale_guard(
        self, calculated_length_cm: float, mesh_raw_length: float
    ) -> float:
        """Return the uniform mesh scale while rejecting invalid/extreme values."""

        physical_length = self._validate_positive_finite(
            calculated_length_cm, "calculated_length_cm"
        )
        raw_mesh_length = self._validate_positive_finite(
            mesh_raw_length, "mesh_raw_length"
        )
        scale = physical_length / raw_mesh_length
        if (
            not math.isfinite(scale)
            or scale < self.MIN_UNIFORM_SCALE
            or scale > self.MAX_UNIFORM_SCALE
        ):
            raise ValueError(
                "uniform scale factor {0:.6g} is outside sanity bounds "
                "[{1:.6g}, {2:.6g}]".format(
                    scale, self.MIN_UNIFORM_SCALE, self.MAX_UNIFORM_SCALE
                )
            )

        LOGGER.info(
            "Uniform scale guard calculated",
            extra={
                "event": "uniform_scale_calculated",
                "calculated_length_cm": physical_length,
                "mesh_raw_length": raw_mesh_length,
                "uniform_scale_factor": scale,
            },
        )
        return float(scale)

    @classmethod
    def _load_image(cls, image_path_or_array: ImageInput) -> np.ndarray:
        if isinstance(image_path_or_array, np.ndarray):
            return cls._validate_image(image_path_or_array)
        if isinstance(image_path_or_array, (str, os.PathLike)):
            image_path = Path(image_path_or_array).expanduser()
            if not image_path.is_file():
                raise FileNotFoundError(
                    "image path does not exist or is not a file: {0}".format(image_path)
                )
            try:
                encoded_image = np.fromfile(str(image_path), dtype=np.uint8)
                image = cv2.imdecode(encoded_image, cv2.IMREAD_UNCHANGED)
            except (OSError, cv2.error) as exc:
                raise ValueError(
                    "failed to read image file: {0}".format(image_path)
                ) from exc
            if image is None or image.size == 0:
                raise ValueError(
                    "file is not a decodable image: {0}".format(image_path)
                )
            return cls._validate_image(image)
        raise TypeError("image_path_or_array must be a path or NumPy array")

    def _create_bev_crop(
        self,
        image: np.ndarray,
        roi_corners_px: np.ndarray,
        homography: np.ndarray,
    ) -> np.ndarray:
        ordered_roi = self.order_corners(roi_corners_px)
        transformed = cv2.perspectiveTransform(
            ordered_roi.reshape(1, 4, 2), homography
        ).reshape(4, 2)
        minimum_xy = np.min(transformed, axis=0)
        maximum_xy = np.max(transformed, axis=0)
        extent = maximum_xy - minimum_xy
        if not np.all(np.isfinite(extent)) or float(np.min(extent)) <= 0.0:
            raise ValueError("cannot create BEV crop from a zero-area ROI")

        pixels_per_cm = min(
            self.BEV_PIXELS_PER_CM,
            float(self.MAX_BEV_DIMENSION_PX - 1) / float(np.max(extent)),
        )
        if not math.isfinite(pixels_per_cm) or pixels_per_cm <= 0.0:
            raise ValueError("invalid BEV output scale")

        output_width = max(2, int(math.ceil(float(extent[0]) * pixels_per_cm)) + 1)
        output_height = max(2, int(math.ceil(float(extent[1]) * pixels_per_cm)) + 1)
        metric_to_output = np.array(
            [
                [pixels_per_cm, 0.0, -float(minimum_xy[0]) * pixels_per_cm],
                [0.0, pixels_per_cm, -float(minimum_xy[1]) * pixels_per_cm],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        image_to_output = np.matmul(metric_to_output, homography)
        warped = cv2.warpPerspective(
            image,
            image_to_output,
            (output_width, output_height),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
        )
        if warped is None or warped.size == 0:
            raise ValueError("OpenCV failed to create the BEV image")
        return warped

    def calibrate_from_image(
        self,
        image_path_or_array: ImageInput,
        manual_a4_corners: Optional[np.ndarray] = None,
        target_roi_corners: Optional[np.ndarray] = None,
        mesh_raw_length: Optional[float] = None,
    ) -> CalibrationResult:
        """Run A4 detection/manual calibration, measurement, scaling, and BEV QA."""

        image = self._load_image(image_path_or_array)
        if manual_a4_corners is None:
            a4_corners = self.detect_a4_corners(image)
            if a4_corners is None:
                raise ValueError(
                    "automatic A4 detection failed; provide manual_a4_corners"
                )
        else:
            a4_corners = self.order_corners(manual_a4_corners)

        homography = self.compute_homography(a4_corners)
        if target_roi_corners is None:
            roi_corners = a4_corners
        else:
            roi_corners = self.order_corners(target_roi_corners)

        floor_length_cm, floor_width_cm = self.calculate_floor_dimensions(
            roi_corners, homography
        )
        uniform_scale_factor = None
        if mesh_raw_length is not None:
            uniform_scale_factor = self.compute_uniform_scale_guard(
                floor_length_cm, mesh_raw_length
            )
        warped_bev_image = self._create_bev_crop(
            image, roi_corners, homography
        )

        LOGGER.info(
            "A4 planar calibration completed",
            extra={
                "event": "a4_calibration_completed",
                "floor_length_cm": floor_length_cm,
                "floor_width_cm": floor_width_cm,
                "uniform_scale_factor": uniform_scale_factor,
                "bev_width_px": int(warped_bev_image.shape[1]),
                "bev_height_px": int(warped_bev_image.shape[0]),
            },
        )
        return CalibrationResult(
            homography_matrix=homography,
            floor_length_cm=floor_length_cm,
            floor_width_cm=floor_width_cm,
            uniform_scale_factor=uniform_scale_factor,
            warped_bev_image=warped_bev_image,
        )


__all__ = ["A4Calibrator", "CalibrationResult"]
