# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- `create_video` uses `-fps_mode vfr` on FFmpeg 5.1 and later (which reject `-vsync`) and keeps `-vsync vfr` on older releases.
- Missing settings are reported as a short list of variable names instead of a Pydantic validation dump (#18).
- `--no-resume` now regenerates images and the final video instead of reusing existing files (#17).
- `--keywords-file` reports file and entry problems as clear errors instead of tracebacks (#14).
- Missing FFmpeg is reported before any API call, with install instructions (#15).
- Keyword overlays containing `:`, `,`, `%` or `\` no longer break the FFmpeg filter (#13).

### Added

- Golden tests for the FFmpeg concat builder (including paths with spaces and quotes, which are now escaped so FFmpeg can open them) and an offline FFmpeg smoke test for `create_video`, run in CI with FFmpeg installed (#2).
- `FFMPEG_TIMEOUT` setting (default 3600 s) so long videos don't hit the old fixed 300 s limit (#16).
- Six-stage text-to-video pipeline: script generation, audio synthesis, transcript, image prompts, image generation and video composition.
- Checkpointed stages, so a run can resume from a failed stage or continue after intermediate outputs are edited.
- `direktor` CLI and Python API, with options for output directory, keyword overlays and running up to a chosen stage.
- S3-compatible storage settings and model configuration through environment variables.
- Dockerfile and `docker-compose.yml` for running tests and lint in a container.
- Documentation site under `documentation/`.

### Changed

- S3/R2 storage is now optional: when `AWS_BUCKET_NAME` is unset, stage 3 passes the WAV file straight to Replicate for transcription instead of uploading it first; when it is set, the existing upload path is kept (#1).
- Videos no longer get "Direktor / AI Video / Automation" captions by default. Overlays only come from `--keywords-file` or `keywords=` (#12).

### Fixed

- Images stay in order in videos with more than 10 images (#11).
- Running without `--output` no longer fails at stage 6 with "are the same file" (#10).

[Unreleased]: https://github.com/Skelf-Research/direktor/commits/main
