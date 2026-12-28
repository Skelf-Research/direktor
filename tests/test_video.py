"""
Tests for video creation.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from direktor.core import video
from direktor.core.exceptions import VideoCreationError
from direktor.core.video import (
    _build_drawtext_filter,
    _escape_filter_path,
    create_video,
)


@pytest.mark.parametrize(
    ("ffmpeg_timeout", "expected_timeout"),
    [(None, 3600), ("12", 12), ("0", None)],
)
def test_create_video_uses_ffmpeg_timeout_setting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ffmpeg_timeout: str | None,
    expected_timeout: int | None,
) -> None:
    """Both FFmpeg calls use FFMPEG_TIMEOUT, with 0 meaning no timeout.

    No API keys and no .env file: reading the timeout must not validate
    settings that local audio and images do not need.
    """
    monkeypatch.chdir(tmp_path)
    for name in (
        "REPLICATE_API_TOKEN",
        "OPENAI_API_KEY",
        "DISTIL_MODEL",
        "BARK_MODEL",
        "FLUX_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    if ffmpeg_timeout is None:
        monkeypatch.delenv("FFMPEG_TIMEOUT", raising=False)
    else:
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


def test_create_video_reads_ffmpeg_timeout_from_dotenv(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """FFMPEG_TIMEOUT in .env still applies, without any API keys."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FFMPEG_TIMEOUT", raising=False)
    (tmp_path / ".env").write_text("FFMPEG_TIMEOUT=12\n", encoding="utf-8")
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
        assert call.kwargs["timeout"] == 12


def test_escape_filter_path_windows_font_path() -> None:
    """A Windows font path survives both FFmpeg parsing levels."""
    font_path = Path(r"C:\fonts\mexcellent_3d.ttf")

    assert _escape_filter_path(font_path) == r"C\\:\\\\fonts\\\\mexcellent_3d.ttf"


def test_build_drawtext_filter_special_characters(tmp_path: Path) -> None:
    """Keywords with filtergraph characters go through textfile= verbatim."""
    keywords = [
        ("AI: the basics", 0.0, 5.0),
        ("Hello, world", 5.0, 10.0),
        ("100%", 10.0, 15.0),
        ("it's", 15.0, 20.0),
    ]
    font_path = Path(r"C:\fonts\mexcellent_3d.ttf")

    filter_string, text_files = _build_drawtext_filter(keywords, font_path, tmp_path)

    expected = ",".join(
        "drawtext=fontfile="
        + r"C\\:\\\\fonts\\\\mexcellent_3d.ttf"
        + ":fontsize=24:fontcolor=white:"
        + "box=1:boxcolor=black@0.5:boxborderw=5:x=(w-tw)/2:y=h-th-20:"
        + f"expansion=none:textfile={tmp_path}/drawtext_keyword_{index}.txt:"
        + f"enable='between(t,{start},{end})'"
        for index, (_, start, end) in enumerate(keywords)
    )
    assert filter_string == expected
    assert [path.read_text(encoding="utf-8") for path in text_files] == [
        keyword for keyword, _, _ in keywords
    ]


def test_build_drawtext_filter_no_keywords(tmp_path: Path) -> None:
    """No keywords means no filter and no text files."""
    filter_string, text_files = _build_drawtext_filter([], Path("font.ttf"), tmp_path)

    assert filter_string == ""
    assert text_files == []


@pytest.mark.parametrize("fail", [False, True], ids=["success", "ffmpeg-failure"])
def test_create_video_preserves_caller_keyword_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail: bool,
) -> None:
    """Overlay files live only for the duration of the final FFmpeg call."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FFMPEG_TIMEOUT", raising=False)
    existing = tmp_path / "drawtext_keyword_0.txt"
    existing.write_bytes(b"caller data")
    overlays: list[Path] = []

    def fake_ffmpeg(
        command: list[str],
        *,
        cwd: Path,
        timeout: float | None = None,
    ) -> None:
        assert timeout == 3600
        if "-filter_complex" in command:
            assert existing.read_bytes() == b"caller data"
            (overlay,) = cwd.glob("*/drawtext_keyword_0.txt")
            overlays.append(overlay)
            assert overlay.read_text(encoding="utf-8") == "new keyword"
            graph = command[command.index("-filter_complex") + 1]
            assert f"textfile={_escape_filter_path(overlay)}:" in graph
            if fail:
                raise RuntimeError("overlay render failed")
        Path(command[-1]).touch()

    monkeypatch.setattr(video, "run_subprocess", fake_ffmpeg)

    def render() -> Path:
        return video.create_video(
            tmp_path / "audio.mp3",
            [tmp_path / "frame.png"],
            [{"time": 1.0}],
            tmp_path,
            [("new keyword", 0.0, 1.0)],
        )

    if fail:
        with pytest.raises(VideoCreationError, match="overlay render failed"):
            render()
    else:
        assert render().is_file()

    assert existing.read_bytes() == b"caller data"
    assert len(overlays) == 1
    assert not overlays[0].parent.exists()
