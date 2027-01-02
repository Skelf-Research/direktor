"""
Tests for the transcript module.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from direktor.core.transcript import aggregate_chunks, generate_transcript


def test_aggregate_chunks_groups_by_duration() -> None:
    """aggregate_chunks should group chunks until the target duration is exceeded."""
    chunks: list[dict[str, Any]] = [
        {"text": "Hello world", "timestamp": [0.0, 5.0]},
        {"text": "This is a test", "timestamp": [5.0, 12.0]},
        {"text": "Another segment", "timestamp": [12.0, 18.0]},
        {"text": "Final segment", "timestamp": [18.0, 25.0]},
    ]
    result = aggregate_chunks(chunks, target_duration=10)
    assert len(result) >= 2
    assert result[0]["text"]
    assert result[0]["timestamp"][0] == pytest.approx(0.0)


def test_aggregate_chunks_empty_input() -> None:
    """aggregate_chunks should return an empty list for empty input."""
    assert aggregate_chunks([]) == []


def test_aggregate_chunks_single_chunk() -> None:
    """aggregate_chunks should preserve a single chunk."""
    chunks = [{"text": "Only one", "timestamp": [0.0, 3.0]}]
    result = aggregate_chunks(chunks, target_duration=10)
    assert len(result) == 1
    assert result[0]["text"] == "Only one"


def _run_generate_transcript(
    tmp_path: Path,
    *,
    fail_first_attempt: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], MagicMock]:
    """Run generate_transcript with FFmpeg, Replicate and S3 mocked.

    Returns the transcript, a capture of what ``replicate.predictions.create``
    received as its ``input`` (with a file handle read out while it was still
    open), and the mock S3 client. With ``fail_first_attempt``, the first
    mocked prediction reads the audio and then raises, so the retry in
    ``run_replicate_model`` makes a second attempt; ``audio_contents``
    records the bytes read on every attempt, in order.
    """
    audio_file = tmp_path / "audio.mp3"
    audio_file.write_bytes(b"fake mp3")
    captured: dict[str, Any] = {"audio_contents": []}

    def _ffmpeg(command: list[str], **kwargs: Any) -> MagicMock:
        Path(command[-1]).write_bytes(b"fake wav")
        return MagicMock(returncode=0, stdout="", stderr="")

    def _replicate_create(model: str, input: dict[str, Any]) -> MagicMock:
        captured["model"] = model
        captured["input"] = dict(input)
        audio = input["audio"]
        if hasattr(audio, "read"):
            captured["audio_name"] = Path(audio.name).name
            captured["audio_content"] = audio.read()
            captured["audio_contents"].append(captured["audio_content"])
        if fail_first_attempt and len(captured["audio_contents"]) == 1:
            raise RuntimeError("transient Replicate failure")
        prediction = MagicMock()
        prediction.status = "succeeded"
        prediction.output = {"chunks": [{"text": "hello", "timestamp": [0.0, 1.0]}]}
        return prediction

    s3_client = MagicMock()
    s3_client.generate_presigned_url.return_value = (
        "https://example.com/audio.wav?signed"
    )

    with (
        patch("direktor.core.transcript.run_subprocess", side_effect=_ffmpeg),
        patch(
            "direktor.core.utils.replicate.predictions.create",
            side_effect=_replicate_create,
        ),
        patch(
            "direktor.core.utils.boto3.client", return_value=s3_client
        ) as boto3_client,
    ):
        transcript = generate_transcript(audio_file, tmp_path)

    captured["boto3_client"] = boto3_client
    return transcript, captured, s3_client


def test_generate_transcript_without_bucket_passes_wav_file_handle(
    env_vars: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Without AWS_BUCKET_NAME, the WAV handle goes straight to Replicate."""
    for key in [
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_ENDPOINT_URL",
        "AWS_BUCKET_NAME",
    ]:
        monkeypatch.delenv(key, raising=False)

    transcript, captured, s3_client = _run_generate_transcript(tmp_path)

    assert transcript["chunks"][0]["text"] == "hello"
    assert captured["model"] == env_vars["DISTIL_MODEL"]
    # The audio input is an open binary file handle for the converted WAV,
    # not a URL string, and its content is readable during the call.
    assert not isinstance(captured["input"]["audio"], str)
    assert hasattr(captured["input"]["audio"], "read")
    assert captured["audio_name"].endswith(".wav")
    assert captured["audio_content"] == b"fake wav"
    assert captured["input"]["task"] == "transcribe"
    assert captured["input"]["language"] == "english"
    assert captured["input"]["timestamp"] == "chunk"
    # No S3/R2 upload happens in this mode.
    captured["boto3_client"].assert_not_called()
    s3_client.upload_file.assert_not_called()


def test_generate_transcript_without_bucket_retry_gets_full_wav_bytes(
    env_vars: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A retry after a failed attempt re-reads the full WAV, not an empty file.

    The first mocked prediction reads the WAV handle to exhaustion and then
    raises; ``run_replicate_model`` rewinds seekable inputs before each
    attempt, so the second attempt must see the same full bytes again.
    """
    for key in [
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_ENDPOINT_URL",
        "AWS_BUCKET_NAME",
    ]:
        monkeypatch.delenv(key, raising=False)

    transcript, captured, s3_client = _run_generate_transcript(
        tmp_path, fail_first_attempt=True
    )

    assert transcript["chunks"][0]["text"] == "hello"
    assert captured["model"] == env_vars["DISTIL_MODEL"]
    # Two attempts, and the retry got the full WAV bytes again rather than
    # the exhausted (empty) handle the first attempt left behind.
    assert captured["audio_contents"] == [b"fake wav", b"fake wav"]
    # Still no S3/R2 upload in this mode, even across the retry.
    captured["boto3_client"].assert_not_called()
    s3_client.upload_file.assert_not_called()


def test_generate_transcript_with_bucket_uploads_and_passes_url(
    env_vars: dict[str, str],
    tmp_path: Path,
) -> None:
    """With AWS_BUCKET_NAME set, the WAV is uploaded and its URL is passed."""
    transcript, captured, s3_client = _run_generate_transcript(tmp_path)

    assert transcript["chunks"][0]["text"] == "hello"
    assert captured["model"] == env_vars["DISTIL_MODEL"]
    assert captured["input"]["audio"] == "https://example.com/audio.wav?signed"
    assert captured["input"]["task"] == "transcribe"
    assert captured["input"]["language"] == "english"
    assert captured["input"]["timestamp"] == "chunk"
    # The existing upload path is kept: upload to the configured bucket,
    # then hand Replicate a presigned URL for that object.
    s3_client.upload_file.assert_called_once()
    upload_args = s3_client.upload_file.call_args.args
    assert upload_args[1] == env_vars["AWS_BUCKET_NAME"]
    assert upload_args[2].endswith(".wav")
    s3_client.generate_presigned_url.assert_called_once()
