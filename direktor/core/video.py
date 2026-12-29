"""
Video creation module for Direktor.

This module handles combining audio and images into the final video.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Sequence
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from PIL import Image

from .config import FONT_PATH
from .exceptions import VideoCreationError
from .logger import get_logger
from .settings import get_ffmpeg_timeout
from .utils import run_subprocess

logger = get_logger("video")


@lru_cache(maxsize=1)
def _ffmpeg_version() -> tuple[int, int] | None:
    """Return the installed FFmpeg ``(major, minor)`` version, if known."""
    try:
        result = subprocess.run(
            ["ffmpeg", "-version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError:
        return None
    match = re.search(r"ffmpeg version (\d+)\.(\d+)", result.stdout)
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _frame_sync_args() -> list[str]:
    """Return the variable-frame-rate option the installed FFmpeg accepts.

    ``-fps_mode`` replaced ``-vsync`` in FFmpeg 5.1, and current FFmpeg
    rejects ``-vsync`` outright, but older releases such as 4.4 do not
    recognise ``-fps_mode``. The README only requires FFmpeg on PATH, so
    pick the spelling by version. An unknown version (for example a git
    build) gets the current spelling.
    """
    version = _ffmpeg_version()
    if version is not None and version < (5, 1):
        return ["-vsync", "vfr"]
    return ["-fps_mode", "vfr"]


def _convert_to_png(image_file: Path, temp_dir: Path) -> Path:
    """Convert a WebP image to PNG for compatibility with FFmpeg."""
    if image_file.suffix.lower() != ".webp":
        return image_file

    png_file = temp_dir / f"{image_file.stem}.png"
    try:
        with Image.open(image_file) as img:
            img.save(png_file, "PNG")
        return png_file
    except Exception as e:
        logger.warning("Failed to convert %s to PNG: %s", image_file, e)
        return image_file


def _escape_concat_path(path: Path) -> str:
    """Escape a path for a quoted ``file`` entry in a concat script.

    The concat demuxer parses the entry like a shell word: a single quote
    inside the quoted path must close the quote, be backslash-escaped and
    reopen it (``'\\''``), otherwise a path such as ``it's a frame.png``
    is truncated at the quote and FFmpeg cannot open the file. Spaces and
    backslashes need no escaping inside the quotes.
    """
    return path.as_posix().replace("'", "'\\''")


def _build_concat_file(
    image_files: Sequence[Path],
    image_prompts: Sequence[dict[str, Any]],
    concat_file: Path,
) -> None:
    """Build an FFmpeg concat demuxer file.

    Durations are derived from the prompt timestamps. The last image is held
    for a negligible duration because the concat demuxer requires a final entry.
    """
    lines: list[str] = []
    for i, (image_file, prompt) in enumerate(
        zip(image_files, image_prompts, strict=False)
    ):
        # Use absolute paths with safe=0 so the concat file is unambiguous.
        lines.append(f"file '{_escape_concat_path(image_file)}'")
        duration = (
            float(prompt["time"])
            if i == 0
            else float(prompt["time"]) - float(image_prompts[i - 1]["time"])
        )
        lines.append(f"duration {duration:.3f}")

    if image_files:
        lines.append(f"file '{_escape_concat_path(image_files[-1])}'")
        lines.append("duration 0.1")

    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _escape_filter_path(path: Path) -> str:
    """Escape a path for use as an FFmpeg filter option value.

    Filter option values pass through two parsing levels (the filtergraph
    parser, then the filter's own option parser), so ``\\``, ``'`` and ``:``
    need heavier escaping than the filtergraph separators ``,``, ``;``,
    ``[`` and ``]``. This keeps paths such as
    ``C:\\fonts\\mexcellent_3d.ttf`` intact.
    """
    replacements = {
        "\\": "\\\\" * 2,
        "'": "\\\\" + "\\'",
        ":": "\\\\:",
        ",": "\\,",
        ";": "\\;",
        "[": "\\[",
        "]": "\\]",
    }
    return "".join(replacements.get(char, char) for char in str(path))


def _build_drawtext_filter(
    keywords: Sequence[tuple[str, float, float]], font_path: Path, text_dir: Path
) -> tuple[str, list[Path]]:
    """Build an FFmpeg drawtext filter string from keyword tuples.

    Each keyword is written to a small text file and referenced with
    ``textfile=`` (with ``expansion=none``), so characters such as ``:``,
    ``,``, ``%``, ``\\``, ``;`` and ``'`` in the keyword render as written
    instead of being parsed as filtergraph syntax or text expansion.

    Returns the filter string and the text files created, which the caller
    should remove once FFmpeg has run.
    """
    filters: list[str] = []
    text_files: list[Path] = []
    for index, (keyword, start_time, end_time) in enumerate(keywords):
        text_file = text_dir / f"drawtext_keyword_{index}.txt"
        text_file.write_text(keyword, encoding="utf-8")
        text_files.append(text_file)
        filters.append(
            f"drawtext=fontfile={_escape_filter_path(font_path)}:"
            f"fontsize=24:fontcolor=white:"
            f"box=1:boxcolor=black@0.5:boxborderw=5:x=(w-tw)/2:y=h-th-20:"
            f"expansion=none:textfile={_escape_filter_path(text_file)}:"
            f"enable='between(t,{start_time},{end_time})'"
        )
    return ",".join(filters), text_files


def create_video(
    audio_file: str | os.PathLike[str],
    image_files: Sequence[str | os.PathLike[str]],
    image_prompts: Sequence[dict[str, Any]],
    temp_dir: str | os.PathLike[str],
    keywords: Sequence[tuple[str, float, float]] | None = None,
    overwrite: bool = False,
) -> Path:
    """Create a video from audio and images with optional keyword overlays.

    Args:
        audio_file: Path to the audio file.
        image_files: List of paths to image files.
        image_prompts: List of image prompts with timestamps.
        temp_dir: Temporary directory for intermediate files.
        keywords: Optional sequence of ``(keyword, start_time, end_time)``
            tuples for overlays.
        overwrite: Re-render even if ``output.mp4`` already exists instead
            of returning it (used when the pipeline runs with
            ``resume=False``).

    Returns:
        Path to the output video file.

    Raises:
        VideoCreationError: If FFmpeg fails or inputs are inconsistent.
    """
    temp_path = Path(temp_dir)
    audio_path = Path(audio_file)
    output_file = temp_path / "output.mp4"

    if output_file.exists() and not overwrite:
        logger.info("Video already exists: %s", output_file)
        return output_file

    if len(image_files) != len(image_prompts):
        raise VideoCreationError(
            f"Number of images ({len(image_files)}) does not match number of "
            f"prompts ({len(image_prompts)})."
        )

    ffmpeg_timeout = get_ffmpeg_timeout()
    png_images = [_convert_to_png(Path(img), temp_path) for img in image_files]
    concat_file = temp_path / "concat.txt"
    temp_video = temp_path / "temp_video.mp4"

    try:
        _build_concat_file(png_images, image_prompts, concat_file)

        run_subprocess(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_file),
                *_frame_sync_args(),
                "-pix_fmt",
                "yuv420p",
                "-vf",
                "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2",
                str(temp_video),
            ],
            cwd=temp_path,
            timeout=ffmpeg_timeout,
        )

        output_command = [
            "ffmpeg",
            "-y",
            "-i",
            str(temp_video),
            "-i",
            str(audio_path),
            "-c:a",
            "aac",
            "-shortest",
            str(output_file),
        ]
        with (
            TemporaryDirectory(dir=temp_path.absolute(), prefix="drawtext-")
            if keywords
            else nullcontext()
        ) as text_dir:
            if keywords and text_dir is not None:
                drawtext_filter, _ = _build_drawtext_filter(
                    keywords, Path(FONT_PATH), Path(text_dir)
                )
                output_command[-4:-4] = ["-filter_complex", drawtext_filter]

            run_subprocess(output_command, cwd=temp_path, timeout=ffmpeg_timeout)
    except Exception as e:
        raise VideoCreationError(f"Video creation failed: {e}") from e
    finally:
        for path in [concat_file, temp_video]:
            try:
                path.unlink()
            except OSError:
                logger.warning("Could not remove temporary file %s", path)
        for png_file in png_images:
            if png_file.suffix.lower() == ".png" and png_file not in [
                Path(img) for img in image_files
            ]:
                try:
                    png_file.unlink()
                except OSError:
                    logger.warning("Could not remove converted image %s", png_file)

    logger.info("Video created: %s", output_file)
    return output_file
