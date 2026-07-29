"""Tests for bounded video input and diverse keyframe ranking."""

import numpy as np
import pytest

from app.config import Settings
from app.services.media_service import MediaInputProcessor, MediaProcessingError


def test_keyframe_selection_prefers_sharp_and_diverse_views() -> None:
    processor = MediaInputProcessor(Settings(_env_file=None))
    dark = np.zeros((12, 12, 3), dtype=np.uint8)
    bright = np.full((12, 12, 3), 255, dtype=np.uint8)
    middle = np.full((12, 12, 3), 128, dtype=np.uint8)
    candidates = [
        (0, 100.0, np.array([1.0, 0.0], dtype=np.float32), dark),
        (5, 10.0, np.array([0.0, 1.0], dtype=np.float32), bright),
        (10, 80.0, np.array([0.9, 0.1], dtype=np.float32), middle),
    ]

    selected = processor._select_keyframes(candidates, requested_count=2)

    assert len(selected) == 2
    assert selected[0] is dark
    assert selected[1] is bright


def test_video_extension_is_validated_before_decoder_start() -> None:
    processor = MediaInputProcessor(Settings(_env_file=None))

    with pytest.raises(MediaProcessingError, match="mp4 or .webm"):
        processor.extract_keyframes(b"not-a-video", ".mov")
