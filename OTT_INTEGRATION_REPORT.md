# OTT integration report

## Base archive
This package is based on `LMB-main (3).zip`. Existing LMB Main files were preserved; no conflicting file was overwritten.

## Existing OTT functionality in LMB Main
The base archive already contains:
- `/ott` and `/ottl` command handlers and callback registration
- OTT downloader helper and status implementation
- platform URL detection
- WVD configuration handler

## Added
- `bot/helper/mirror_leech_utils/download_utils/ott_search.py` — the non-DRM catalogue search helper from the OTT add-on.

## Not integrated
The add-on's `ott_dl.py`, `ott_download.py`, `universal_ott_downloader.py`, `drm_bypass_engine.py`, `links_utils.py`, `bot_commands.py`, and `bot/modules/__init__.py` conflict with existing LMB Main files. They were not copied over because replacing them could regress existing features.

The add-on's Widevine licence-key extraction and DRM decryption workflow is intentionally excluded. Use official provider playback/download APIs and content you are authorized to access.

## Important
The new search helper is included as a standalone module, but no `/otts` command is registered in this package. Existing `/ott` and `/ottl` functionality remains the integrated, registered OTT workflow.
