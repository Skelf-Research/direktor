"""--no-resume (overwrite=True) regenerates images and the final video."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from direktor.core import images, video


def test_generate_images_reuses_existing_by_default(tmp_path: Path) -> None:
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    (image_dir / "image_0.webp").write_bytes(b"old")

    with patch.object(images, "run_replicate_model") as run_model:
        result = images.generate_images([{"prompt": "a cat"}], tmp_path)

    run_model.assert_not_called()
    assert result == [image_dir / "image_0.webp"]


def test_generate_images_overwrite_regenerates_existing(tmp_path: Path) -> None:
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    (image_dir / "image_0.webp").write_bytes(b"old")

    with (
        patch.object(
            images, "run_replicate_model", return_value="https://x/img.webp"
        ) as run_model,
        patch.object(images, "download_file") as download,
        patch.object(images, "get_settings", return_value=MagicMock(flux_model="flux")),
    ):
        result = images.generate_images([{"prompt": "a cat"}], tmp_path, overwrite=True)

    run_model.assert_called_once()
    download.assert_called_once_with("https://x/img.webp", image_dir / "image_0.webp")
    assert result == [image_dir / "image_0.webp"]


def test_create_video_returns_existing_by_default(tmp_path: Path) -> None:
    (tmp_path / "output.mp4").write_bytes(b"old")

    with patch.object(video, "run_subprocess") as run_ffmpeg:
        result = video.create_video(
            tmp_path / "audio.wav",
            [tmp_path / "image_0.png"],
            [{"time": 0}],
            tmp_path,
        )

    run_ffmpeg.assert_not_called()
    assert result == tmp_path / "output.mp4"


def test_create_video_overwrite_rerenders_existing(tmp_path: Path) -> None:
    (tmp_path / "output.mp4").write_bytes(b"old")
    image = tmp_path / "image_0.png"
    image.write_bytes(b"png")

    with patch.object(video, "run_subprocess") as run_ffmpeg:
        result = video.create_video(
            tmp_path / "audio.wav",
            [image],
            [{"time": 0}],
            tmp_path,
            overwrite=True,
        )

    assert run_ffmpeg.call_count == 2
    for call in run_ffmpeg.call_args_list:
        assert call.args[0][:2] == ["ffmpeg", "-y"]
    assert result == tmp_path / "output.mp4"
