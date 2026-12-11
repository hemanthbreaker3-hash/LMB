from ...ext_utils.status_utils import (
    MirrorStatus,
    get_readable_file_size,
    get_readable_time,
)


class CrunchyrollStatus:
    def __init__(self, listener, obj, gid):
        self._obj = obj
        self._gid = gid
        self.listener = listener
        self.engine = "Crunchyroll"
        self.tool = "crunchyroll"

    def gid(self):
        return self._gid

    def processed_bytes(self):
        return get_readable_file_size(self._obj.downloaded_bytes)

    def size(self):
        return get_readable_file_size(self._obj.total_bytes or self.listener.size)

    def status(self):
        return MirrorStatus.STATUS_DOWNLOAD

    def name(self):
        stage = getattr(self._obj, "stage", "")
        base = self.listener.name or "Crunchyroll"
        return f"[{stage}] {base}" if stage else base

    def progress(self):
        return f"{round(self._obj.progress, 2)}%"

    def speed(self):
        return f"{get_readable_file_size(self._obj.download_speed)}/s"

    def eta(self):
        try:
            total = self._obj.total_bytes or self.listener.size
            if total > 0 and self._obj.download_speed > 0:
                seconds = (total - self._obj.downloaded_bytes) / self._obj.download_speed
                return get_readable_time(max(0, seconds))
        except (ZeroDivisionError, TypeError):
            pass
        return "-"

    def task(self):
        return self._obj
