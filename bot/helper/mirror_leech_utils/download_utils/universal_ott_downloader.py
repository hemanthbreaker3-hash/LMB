import os
from urllib.request import Request, urlopen

from .... import LOGGER
from ....core.tg_client import TgClient
from ...ext_utils.bot_utils import sync_to_async
from ...ext_utils.drm_bypass_engine import DRMBypassEngine


class UniversalOTTDownloader:
    """Unified OTT helper using DRMBypassEngine for per-OTT Widevine key extraction & decryption."""

    def __init__(self, user_id, tg_client=None, ott_type="generic"):
        self.user_id = user_id
        self.tg_client = tg_client or TgClient.bot
        self.ott_type = str(ott_type or "generic").strip().lower()
        self.drm_engine = DRMBypassEngine(user_id, ott_type=self.ott_type)
        self.selected_quality = "1080p"
        self.selected_episode = 1

    async def download_with_drm_bypass(
        self,
        stream_url: str,
        license_url: str,
        init_data_b64: str,
        out_dir: str,
        filename: str = "output.mp4",
        headers: dict | None = None,
    ):
        LOGGER.info(f"Starting DRM Bypass Download for {self.ott_type}")
        kid, key = await sync_to_async(
            self.drm_engine.extract_key, license_url, init_data_b64, headers
        )
        if not kid or not key:
            return False, "Failed to extract DRM Key"

        os.makedirs(out_dir, exist_ok=True)
        encrypted_path = os.path.join(out_dir, f".enc_{filename}")
        final_path = os.path.join(out_dir, filename)

        def _dl():
            req = Request(stream_url, headers=headers or {"User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=120) as resp, open(encrypted_path, "wb") as out_f:
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    out_f.write(chunk)

        try:
            await sync_to_async(_dl)
        except Exception as e:
            LOGGER.error(f"Failed to download encrypted stream: {e}")
            return False, f"Failed to download stream: {e}"

        success = await sync_to_async(
            self.drm_engine.decrypt_stream, encrypted_path, final_path, kid, key
        )
        if os.path.isfile(encrypted_path):
            try:
                os.remove(encrypted_path)
            except Exception:
                pass
        if success:
            return True, final_path
        return False, "Decryption failed"
