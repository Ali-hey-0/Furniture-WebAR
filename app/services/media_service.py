"""Validated multi-view and short-video input preparation.

Video decoding is intentionally isolated from the FastAPI route so it can run
off the event loop and be replaced by a worker process in a later deployment.
"""

import logging
import math
import os
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

import cv2
import numpy as np

from app.config import Settings


LOGGER = logging.getLogger(__name__)


class MediaProcessingError(ValueError):
    """Raised when a submitted video cannot yield usable image keyframes."""


class MediaInputProcessor:
    """Extract sharp, visually diverse JPEG keyframes from a short video."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or Settings()

    @staticmethod
    def _frame_metrics(frame: np.ndarray) -> Tuple[float, np.ndarray]:
        if (
            not isinstance(frame, np.ndarray)
            or frame.ndim != 3
            or frame.shape[2] != 3
            or frame.size == 0
        ):
            raise MediaProcessingError("video decoder returned an invalid frame")
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        histogram = cv2.calcHist(
            [cv2.resize(gray, (160, 90), interpolation=cv2.INTER_AREA)],
            [0],
            None,
            [32],
            [0, 256],
        )
        cv2.normalize(histogram, histogram, alpha=1.0, norm_type=cv2.NORM_L1)
        return sharpness, histogram.reshape(-1)

    @staticmethod
    def _encode_frame(frame: np.ndarray) -> bytes:
        encoded, payload = cv2.imencode(
            ".jpg",
            frame,
            (int(cv2.IMWRITE_JPEG_QUALITY), 92),
        )
        if not encoded:
            raise MediaProcessingError("selected video frame could not be encoded")
        return bytes(payload)

    def _select_keyframes(
        self,
        candidates: List[Tuple[int, float, np.ndarray, np.ndarray]],
        requested_count: int,
    ) -> List[np.ndarray]:
        if not candidates:
            return []
        # Start from a sharp frame, then reward histogram/temporal diversity.
        selected = [
            max(candidates, key=lambda item: (item[1], -item[0]))
        ]
        remaining = [
            item for item in candidates if item is not selected[0]
        ]
        maximum_frame_index = max(item[0] for item in candidates) or 1
        maximum_sharpness = max(item[1] for item in candidates) or 1.0
        while remaining and len(selected) < requested_count:
            def diversity_score(
                candidate: Tuple[int, float, np.ndarray, np.ndarray]
            ) -> float:
                histogram_distance = min(
                    float(
                        cv2.compareHist(
                            candidate[2].astype(np.float32),
                            chosen[2].astype(np.float32),
                            cv2.HISTCMP_BHATTACHARYYA,
                        )
                    )
                    for chosen in selected
                )
                temporal_distance = min(
                    abs(candidate[0] - chosen[0])
                    / float(maximum_frame_index)
                    for chosen in selected
                )
                sharpness_score = min(
                    1.0, candidate[1] / float(maximum_sharpness)
                )
                return (
                    histogram_distance * 0.55
                    + temporal_distance * 0.30
                    + sharpness_score * 0.15
                )

            chosen = max(
                remaining,
                key=lambda item: (diversity_score(item), item[1]),
            )
            selected.append(chosen)
            remaining = [item for item in remaining if item is not chosen]
        selected.sort(key=lambda item: item[0])
        return [item[3] for item in selected]

    def extract_keyframes(
        self,
        video_bytes: bytes,
        file_extension: str = ".mp4",
    ) -> List[bytes]:
        """Decode a bounded sample and return sharp, diverse JPEG frames."""

        if not isinstance(video_bytes, bytes):
            raise TypeError("video_bytes must be bytes")
        if not video_bytes:
            raise MediaProcessingError("video_bytes must not be empty")
        if len(video_bytes) > self.settings.MAX_VIDEO_UPLOAD_BYTES:
            raise MediaProcessingError(
                "video exceeds maximum upload size of {0} bytes".format(
                    self.settings.MAX_VIDEO_UPLOAD_BYTES
                )
            )
        normalized_extension = file_extension.strip().lower()
        if normalized_extension not in (".mp4", ".webm"):
            raise MediaProcessingError("video must use .mp4 or .webm")

        temporary_path = None  # type: Optional[Path]
        capture = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix="webar-video-",
                suffix=normalized_extension,
                delete=False,
            ) as temporary_file:
                temporary_file.write(video_bytes)
                temporary_path = Path(temporary_file.name)

            capture = cv2.VideoCapture(str(temporary_path))
            if not capture.isOpened():
                raise MediaProcessingError("video codec or container is unsupported")

            reported_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
            decode_limit = self.settings.VIDEO_MAX_DECODE_FRAMES
            if reported_frames > 0:
                sampling_stride = max(
                    1, int(math.ceil(reported_frames / float(decode_limit)))
                )
            else:
                sampling_stride = 1

            candidates = []  # type: List[Tuple[int, float, np.ndarray, np.ndarray]]
            frame_index = 0
            sampled_count = 0
            while sampled_count < decode_limit:
                success, frame = capture.read()
                if not success:
                    break
                if frame_index % sampling_stride == 0:
                    sharpness, histogram = self._frame_metrics(frame)
                    candidates.append(
                        (frame_index, sharpness, histogram, frame.copy())
                    )
                    sampled_count += 1
                frame_index += 1

            selected_frames = self._select_keyframes(
                candidates, self.settings.VIDEO_KEYFRAME_COUNT
            )
            if not selected_frames:
                raise MediaProcessingError(
                    "video did not contain any decodable frames"
                )
            encoded_frames = [
                self._encode_frame(frame) for frame in selected_frames
            ]
            LOGGER.info(
                "Video keyframes extracted",
                extra={
                    "event": "video_keyframes_extracted",
                    "decoded_frame_count": frame_index,
                    "candidate_frame_count": len(candidates),
                    "selected_frame_count": len(encoded_frames),
                },
            )
            return encoded_frames
        except MediaProcessingError:
            raise
        except (cv2.error, OSError, ValueError) as exc:
            raise MediaProcessingError(
                "video frame extraction failed: {0}".format(type(exc).__name__)
            ) from exc
        finally:
            if capture is not None:
                capture.release()
            if temporary_path is not None:
                try:
                    os.unlink(str(temporary_path))
                except OSError:
                    pass


__all__ = ["MediaInputProcessor", "MediaProcessingError"]
