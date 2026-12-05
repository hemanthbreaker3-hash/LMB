import logging
import os
import time
import urllib.request

BASE_URL = (os.environ.get("BASE_URL") or "").strip().rstrip("/") or None
PORT = os.environ.get("PORT")


def check_status() -> bool:
    if not BASE_URL:
        return False
    try:
        req = urllib.request.Request(BASE_URL, method="GET")
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 500
    except Exception as e:
        logging.error("alive.py: %s", e)
        return False


if __name__ == "__main__" and PORT and BASE_URL:
    while True:
        time.sleep(400 if check_status() else 5)
