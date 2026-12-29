"""
Tests for video creation.
"""

from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from direktor.core import video
from direktor.core.exceptions import VideoCreationError
from direktor.core.video import (
    _build_concat_file,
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


def test_build_concat_file_durations_and_trailing_entry(tmp_path: Path) -> None:
    """First duration is its timestamp, later ones are deltas, then a hold."""
    images = [tmp_path / f"frame_{index}.png" for index in range(3)]
    prompts = [{"time": 2.0}, {"time": 5.5}, {"time": 6.25}]
    concat_file = tmp_path / "concat.txt"

    _build_concat_file(images, prompts, concat_file)

    assert concat_file.read_text(encoding="utf-8") == (
        f"file '{images[0].as_posix()}'\n"
        "duration 2.000\n"
        f"file '{images[1].as_posix()}'\n"
        "duration 3.500\n"
        f"file '{images[2].as_posix()}'\n"
        "duration 0.750\n"
        f"file '{images[2].as_posix()}'\n"
        "duration 0.1\n"
    )


def test_build_concat_file_paths_with_spaces_and_quotes(tmp_path: Path) -> None:
    """Spaces stay verbatim; a quote is escaped the way FFmpeg parses it."""
    image = tmp_path / "it's a frame.png"
    concat_file = tmp_path / "concat.txt"

    _build_concat_file([image], [{"time": 1.0}], concat_file)

    escaped = image.as_posix().replace("'", "'\\''")
    assert concat_file.read_text(encoding="utf-8") == (
        f"file '{escaped}'\nduration 1.000\nfile '{escaped}'\nduration 0.1\n"
    )


def test_build_concat_file_no_images(tmp_path: Path) -> None:
    """No images means just the trailing newline, no dangling file entry."""
    concat_file = tmp_path / "concat.txt"

    _build_concat_file([], [], concat_file)

    assert concat_file.read_text(encoding="utf-8") == "\n"


@pytest.mark.parametrize(
    ("ffmpeg_version", "sync_flag", "other_flag"),
    [((4, 4), "-vsync", "-fps_mode"), ((5, 1), "-fps_mode", "-vsync")],
)
def test_create_video_frame_sync_args_match_ffmpeg_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ffmpeg_version: tuple[int, int],
    sync_flag: str,
    other_flag: str,
) -> None:
    """FFmpeg before 5.1 gets -vsync vfr; 5.1 and later get -fps_mode vfr."""
    monkeypatch.setattr(video, "_ffmpeg_version", lambda: ffmpeg_version)
    commands: list[list[str]] = []

    def fake_ffmpeg(
        command: list[str],
        *,
        cwd: Path,
        timeout: float | None = None,
    ) -> None:
        commands.append(command)
        Path(command[-1]).touch()

    monkeypatch.setattr(video, "run_subprocess", fake_ffmpeg)

    video.create_video(
        tmp_path / "audio.mp3",
        [tmp_path / "frame.png"],
        [{"time": 1.0}],
        tmp_path,
    )

    command = commands[0]
    assert sync_flag in command
    assert command[command.index(sync_flag) + 1] == "vfr"
    assert other_flag not in command


@pytest.mark.ffmpeg
@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)
def test_create_video_ffmpeg_smoke(tmp_path: Path) -> None:
    """Offline end-to-end render: three PNGs plus silent audio, no API keys."""

    images = []
    for index, colour in enumerate([(255, 0, 0), (0, 255, 0), (0, 0, 255)]):
        # A quote and spaces in one name: the concat script must escape it.
        image = tmp_path / (f"frame_{index}.png" if index else "it's frame 0.png")
        Image.new("RGB", (64, 36), colour).save(image)
        images.append(image)

    audio = tmp_path / "silence.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\x00\x00" * 8000 * 3)

    output = video.create_video(
        audio,
        images,
        [{"time": 1.0}, {"time": 2.0}, {"time": 3.0}],
        tmp_path,
    )

    assert output == tmp_path / "output.mp4"
    assert output.is_file() and output.stat().st_size > 0
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert 2.5 < float(probe.stdout.strip()) < 3.5
