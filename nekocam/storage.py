"""Clip listing and retention.

Layout: CLIPS_DIR/YYYY-MM-DD/HHMMSS.{mp4,jpg,json}. Files named *.part.mp4 are
still being written and are never listed or deleted. An empty HHMMSS.keep file
marks a clip the user chose to keep: retention never deletes it (it still counts
toward the size limit, so other clips go sooner).
"""

import json
import logging
import re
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
                "kept": mp4.with_suffix(".keep").exists(),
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
            kept = sum(1 for f in files if f.suffix == ".keep")
            out.append({"day": day, "clips": clips, "kept": kept,
                        "bytes": sum(f.stat().st_size for f in files)})
        return out

    def kept_clips(self) -> list[dict]:
        return [c for day in self.days() for c in self.clips(day) if c["kept"]]

    def set_keep(self, day: str, clip: str, keep: bool) -> bool:
        """Mark or unmark a clip as kept. False if the clip does not exist."""
        mp4 = self.path(day, clip, "mp4")
        if mp4 is None:
            return False
        marker = mp4.with_suffix(".keep")
        if keep:
            marker.touch()
        else:
            marker.unlink(missing_ok=True)
        log.info("clip %s/%s %s", day, clip, "kept" if keep else "unkept")
        return True

    def usage(self) -> int:
        return sum(f.stat().st_size for f in self.dir.rglob("*") if f.is_file())

    def delete_clip(self, day: str, clip: str) -> str:
        """User-requested delete: "ok", "missing", or "kept" (unkeep it first)."""
        mp4 = self.path(day, clip, "mp4")
        if mp4 is None:
            return "missing"
        if mp4.with_suffix(".keep").exists():
            return "kept"
        self._delete(mp4)
        self._rmdir_if_empty(day)
        log.info("clip %s/%s deleted by user", day, clip)
        return "ok"

    # -- retention ------------------------------------------------------------

    def _deletable(self, day: str) -> list[Path]:
        """Finished, not-kept clips of one day, oldest first."""
        return [m for m in sorted((self.dir / day).glob("*.mp4"))
                if CLIP_RE.match(m.stem) and not m.with_suffix(".keep").exists()]

    @staticmethod
    def _delete(mp4: Path) -> int:
        freed = 0
        for ext in (".mp4", ".jpg", ".json"):
            f = mp4.with_suffix(ext)
            if f.exists():
                freed += f.stat().st_size
                f.unlink()
        return freed

    def _rmdir_if_empty(self, day: str) -> None:
        d = self.dir / day
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()

    def cleanup(self) -> None:
        cutoff = date.today() - timedelta(days=self.retention_days)
        for day in self.days() if self.retention_days > 0 else []:
            if datetime.strptime(day, "%Y-%m-%d").date() < cutoff:
                for mp4 in self._deletable(day):
                    self._delete(mp4)
                log.info("retention: deleted unkept clips of %s (older than %d days)",
                         day, self.retention_days)
                self._rmdir_if_empty(day)
        total = self.usage()
        if total <= self.max_bytes:
            return
        # Oldest first until under the size limit; kept clips are skipped.
        for day in sorted(self.days()):
            for mp4 in self._deletable(day):
                total -= self._delete(mp4)
                log.info("retention: deleted %s/%s (size limit)", day, mp4.stem)
                if total <= self.max_bytes:
                    break
            self._rmdir_if_empty(day)
            if total <= self.max_bytes:
                return
        log.warning("retention: still over the size limit after deleting all unkept clips "
                    "(%.1f GB, mostly kept clips)", total / 1024**3)

    def start_cleanup_thread(self, interval_s: float = 600) -> None:
        def loop():
            while True:
                try:
                    self.cleanup()
                except Exception:
                    log.exception("retention cleanup failed")
                time.sleep(interval_s)
        threading.Thread(target=loop, name="retention", daemon=True).start()
