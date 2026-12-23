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

## OTT catalogue search update

- `/ott <query>` and `/ottl <query>` search the configured OTT catalogues.
- Provider aliases search the selected catalogue: `/jiohotstar`, `/hotstar`, `/prime`, `/primevideo`, `/mx`, `/mxplayer`, `/voot`, and `/vootkids`.
- JioHotstar and MX Player use their public catalogue search endpoints when available.
- Prime Video and Voot Kids provide official provider-search links because a stable public catalogue API is not configured.
- Search results are catalogue links only. Open a result and submit its provider title URL to `/ott` or `/ottl` to start a download/leech task.
- This update does not add DRM circumvention or licence-key extraction.

# OTT integration update

- Added `/netflix <query>` as a catalogue-search command.
- Added Netflix to `/ott <query>` and `/ottl <query>` aggregate catalogue search.
- Added `/netflixleech <query>` as a search-only alias; it does not download Netflix content.
- Netflix search opens Netflix's official search page. Authentication/availability is controlled by Netflix.
- Netflix URLs are intentionally not accepted by the OTT downloader. No DRM, licence-key, or protected-stream extraction is implemented.
- Existing supported OTT downloader routes remain unchanged.
