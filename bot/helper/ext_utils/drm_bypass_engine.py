import base64
import os
import shutil
import subprocess
import time
from urllib.request import Request, urlopen

from ... import LOGGER
from ...core.config_manager import BinConfig, Config

try:
    from pywidevine.cdm import Cdm
    from pywidevine.device import Device
    from pywidevine.pssh import PSSH
except Exception:
    Cdm = None
    Device = None
    PSSH = None


class DRMBypassEngine:
    """Widevine L3 CDM key extractor and stream decryptor with per-OTT .wvd routing."""

    def __init__(self, user_id, ott_type="generic"):
        self.user_id = user_id
        self.ott_type = str(ott_type or "generic").strip().lower()
        self.session_dir = os.path.join(".sessions", "drm", str(user_id))
        os.makedirs(self.session_dir, exist_ok=True)

    def _resolve_wvd_path(self):
        wvd_file_map = {
            "jiohotstar": getattr(Config, "WVD_JIOHOTSTAR", "devices/jiohotstar.wvd") or "devices/jiohotstar.wvd",
            "hotstar": getattr(Config, "WVD_JIOHOTSTAR", "devices/jiohotstar.wvd") or "devices/jiohotstar.wvd",
            "vootkids": getattr(Config, "WVD_VOOTKIDS", "devices/vootkids.wvd") or "devices/vootkids.wvd",
            "voot": getattr(Config, "WVD_VOOTKIDS", "devices/vootkids.wvd") or "devices/vootkids.wvd",
            "crunchyroll": getattr(Config, "WVD_CRUNCHYROLL", "devices/crunchyroll.wvd") or "devices/crunchyroll.wvd",
            "generic": "devices/default.wvd",
        }
        candidates = [
            wvd_file_map.get(self.ott_type, ""),
            f"devices/{self.ott_type}.wvd",
            "devices/default.wvd",
            os.path.join("LastPerson07", "LastPerson07.wvd"),
            os.path.join("crunchyroll", "LastPerson07.wvd"),
            os.path.join("wvd", "LastPerson07.wvd"),
            "LastPerson07.wvd",
        ]
        for cand in candidates:
            if cand and os.path.isfile(cand):
                return cand
        return None

    def get_widevine_device(self):
        if Device is None:
            raise RuntimeError("pywidevine is not installed.")
        wvd_path = self._resolve_wvd_path()
        if not wvd_path:
            raise FileNotFoundError(
                f"No Widevine CDM (.wvd) found for '{self.ott_type}'. Upload one with /setwvd {self.ott_type}."
            )
        return Device.load(wvd_path)

    def extract_key(self, license_url, init_data_b64, headers=None, retries=3):
        """Extract (kid, key) hex strings from a Widevine license server with retries."""
        if Cdm is None or PSSH is None:
            LOGGER.error("pywidevine is not installed; cannot extract DRM key.")
            return None, None

        try:
            device = self.get_widevine_device()
            cdm = Cdm.from_device(device)
            pssh = PSSH(init_data_b64)
        except Exception as e:
            LOGGER.error(f"DRM device/PSSH initialization failed: {e}")
            return None, None

        req_headers = {
            "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36",
            "Content-Type": "application/octet-stream",
        }
        if isinstance(headers, dict):
            req_headers.update(headers)

        for attempt in range(max(1, int(retries))):
            session_id = cdm.open()
            try:
                challenge = cdm.get_license_challenge(session_id, pssh)
                req = Request(license_url, data=challenge, headers=req_headers, method="POST")
                with urlopen(req, timeout=20) as resp:
                    license_bytes = resp.read()
                cdm.parse_license(session_id, base64.b64encode(license_bytes).decode("ascii"))
                for k in cdm.get_keys(session_id):
                    if getattr(k, "type", "CONTENT") == "CONTENT":
                        kid_hex = k.kid.hex if hasattr(k.kid, "hex") else str(k.kid).replace("-", "")
                        key_hex = k.key.hex() if isinstance(k.key, (bytes, bytearray)) else str(k.key)
                        return kid_hex, key_hex
            except Exception as e:
                LOGGER.warning(f"Key extraction attempt {attempt + 1}/{retries} failed: {e}")
                if attempt + 1 < retries:
                    time.sleep(2 ** attempt)
            finally:
                try:
                    cdm.close(session_id)
                except Exception:
                    pass

        LOGGER.error("Failed to extract DRM key after multiple attempts")
        return None, None

    def decrypt_stream(self, encrypted_path, output_path, kid, key):
        """Decrypt an encrypted MP4/M4S stream using mp4decrypt or ffmpeg."""
        if not encrypted_path or not os.path.isfile(encrypted_path):
            return False
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        mp4dec = shutil.which("mp4decrypt")
        if mp4dec and kid and key:
            cmd = [mp4dec, "--key", f"{kid}:{key}", encrypted_path, output_path]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
                return True
        if key:
            cmd = [
                BinConfig.FFMPEG_NAME,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-decryption_key",
                key,
                "-i",
                encrypted_path,
                "-c",
                "copy",
                output_path,
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0
        return False
