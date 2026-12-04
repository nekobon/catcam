"""Clip listing and retention.

Layout: CLIPS_DIR/YYYY-MM-DD/HHMMSS.{mp4,jpg,json}. Files named *.part.mp4 are
still being written and are never listed or deleted.
"""

import json
import logging
import re
import shutil
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CLIP_RE = re.compile(r"^\d{6}$")


class ClipStore:
    def __init__(self, clips_dir: Path, retention_days: int = 0, max_bytes: int = 20 * 1024**3):
        # retention_days <= 0: no age limit, only the size limit deletes clips.
        self.dir = clips_dir
        self.retention_days = retention_days
        self.max_bytes = max_bytes
        self.dir.mkdir(parents=True, exist_ok=True)
        # A *.part.mp4 at startup was cut off by a crash or power loss. Without
        # the index written at the end (faststart), it cannot be played.
        for part in self.dir.glob("*/*.part.mp4"):
            log.warning("removing unfinished clip %s", part)
            part.unlink(missing_ok=True)

    # -- lookup ---------------------------------------------------------------

    def path(self, day: str, clip: str, ext: str) -> Path | None:
        """Validated path to one clip file, or None. Guards against path tricks."""
        if not DAY_RE.match(day) or not CLIP_RE.match(clip) or ext not in ("mp4", "jpg", "json"):
            return None
        p = self.dir / day / f"{clip}.{ext}"
        return p if p.is_file() else None

    def days(self) -> list[str]:
        return sorted((d.name for d in self.dir.iterdir() if d.is_dir() and DAY_RE.match(d.name)),
                      reverse=True)

    def clips(self, day: str) -> list[dict]:
        if not DAY_RE.match(day) or not (self.dir / day).is_dir():
            return []
        out = []
        for mp4 in sorted((self.dir / day).glob("*.mp4"), reverse=True):
            clip = mp4.stem
            if not CLIP_RE.match(clip):
                continue  # skips *.part.mp4
            meta = {}
            try:
                meta = json.loads(mp4.with_suffix(".json").read_text())
            except (OSError, ValueError):
                pass
            out.append({
                "day": day, "id": clip,
                "time": f"{clip[:2]}:{clip[2:4]}:{clip[4:]}",
                "duration_s": meta.get("duration_s"),
                "peak_area": meta.get("peak_area"),
                "size_bytes": meta.get("size_bytes") or mp4.stat().st_size,
                "thumb": mp4.with_suffix(".jpg").is_file(),
            })
        return out

    def day_summary(self) -> list[dict]:
        out = []
        for day in self.days():
            files = [f for f in (self.dir / day).iterdir() if f.is_file()]
            clips = sum(1 for f in files if f.suffix == ".mp4" and CLIP_RE.match(f.stem))
            out.append({"day": day, "clips": clips, "bytes": sum(f.stat().st_size for f in files)})
        return out

    def usage(self) -> int:
        return sum(f.stat().st_size for f in self.dir.rglob("*") if f.is_file())

    # -- retention ------------------------------------------------------------

    def cleanup(self) -> None:
        cutoff = date.today() - timedelta(days=self.retention_days)
        for day in self.days() if self.retention_days > 0 else []:
            if datetime.strptime(day, "%Y-%m-%d").date() < cutoff:
                log.info("retention: deleting %s (older than %d days)", day, self.retention_days)
                shutil.rmtree(self.dir / day, ignore_errors=True)
        total = self.usage()
        if total <= self.max_bytes:
            return
        # Oldest first until under the size limit.
        for day in sorted(self.days()):
            for mp4 in sorted((self.dir / day).glob("*.mp4")):
                if not CLIP_RE.match(mp4.stem):
                    continue
                for ext in (".mp4", ".jpg", ".json"):
                    f = mp4.with_suffix(ext)
                    if f.exists():
                        total -= f.stat().st_size
                        f.unlink()
                log.info("retention: deleted %s/%s (size limit)", day, mp4.stem)
                if total <= self.max_bytes:
                    break
            if not any((self.dir / day).iterdir()):
                (self.dir / day).rmdir()
            if total <= self.max_bytes:
                return

    def start_cleanup_thread(self, interval_s: float = 600) -> None:
        def loop():
            while True:
                try:
                    self.cleanup()
                except Exception:
                    log.exception("retention cleanup failed")
                time.sleep(interval_s)
        threading.Thread(target=loop, name="retention", daemon=True).start()
