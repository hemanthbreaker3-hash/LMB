# LMB repository audit and fixes

## Applied in this pass

- Fixed the secondary FFmpeg stream-selection prompt so it accepts both the task owner and an explicitly assigned operator, matching the primary video-tool selector.
- Scoped text replies for the secondary selector to the task chat or the task owner's private chat, preventing unrelated chats from satisfying an active stream-selection prompt.
- Added dependency-free structural tests for video-tool menu-to-executor dispatch coverage, operator access in the secondary selector, and Python source parseability.

## Validation

- All Python sources compile with `compileall`.
- Structural test suite: 3 passed.
- The repository contains no pre-existing test suite.

## Not claimed as validated

This environment does not have the bot's runtime dependencies installed (the initial import check stops at missing `apscheduler`), and no Telegram bot credentials, database, downloader services, FFmpeg media fixtures, or live VPS are available here. Therefore live Telegram callback execution, downloader integrations, database operations, upload flows, and every external plugin/service integration still require deployment-level testing. This archive is not represented as a proof that every runtime workflow has been exercised.

## Track Manager (`-tm`) regression repair

- Centralized FFmpeg stream-map construction. Only explicitly selected audio and subtitle streams are mapped, in the user's requested order; empty selections explicitly disable that stream type.
- Added post-remux stream-count verification for video, audio, and subtitles. The source file is not replaced unless the output matches the selected track counts.
- Failed or invalid remuxes are logged and reported to the task chat; the original file is retained.
- Prevented an audio-only file from being replaced with an invalid zero-stream output when every track is deselected.
- Added unit and FFmpeg integration regression tests for partial selection, empty selection, external input mapping, and audio/subtitle stream removal.

## Latest validation

- `pytest -q tests`: 9 passed.
- `python -m compileall -q bot`: passed.
- FFmpeg integration tests generated real MKV fixtures and confirmed that deselected audio and subtitle streams are absent from the output.
- Live Telegram callback, web-sync, and VPS execution remain untested because this environment has no bot credentials or running bot services.
