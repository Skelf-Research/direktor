"""
Tests for video creation.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from direktor.core.video import create_video


@pytest.mark.parametrize(
    ("ffmpeg_timeout", "expected_timeout"),
    [("12", 12), ("0", None)],
)
def test_create_video_uses_ffmpeg_timeout_setting(
    env_vars: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ffmpeg_timeout: str,
    expected_timeout: int | None,
) -> None:
    """FFmpeg calls should use FFMPEG_TIMEOUT, with 0 meaning no timeout."""
    monkeypatch.setenv("FFMPEG_TIMEOUT", ffmpeg_timeout)
    image_file = tmp_path / "image_0.jpg"
    image_file.write_bytes(b"fake image")

    with patch("direktor.core.video.run_subprocess") as mock_run:
        create_video(
            tmp_path / "audio.mp3",
            [image_file],
            [{"time": 0}],
            tmp_path,
        )

    assert mock_run.call_count == 2
    for call in mock_run.call_args_list:
        assert call.kwargs["timeout"] == expected_timeout
