"""Clip writer: pipes JPEG frames into ffmpeg -> H.264 mp4 (+faststart).

Files are written as *.part.mp4 and renamed when complete, so the web UI never
lists half-written clips. Each clip gets a thumbnail (.jpg) and metadata (.json).
"""

import json
import logging
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .capture import Frame

log = logging.getLogger(__name__)


class ClipWriter:
    def __init__(self, clips_dir: Path, start_ts: float, fps: float, crf: int = 26,
                 preset: str = "veryfast"):
        self.fps = fps
        self.start_ts = start_ts
        dt = datetime.fromtimestamp(start_ts)
        day_dir = clips_dir / dt.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        self.base = day_dir / dt.strftime("%H%M%S")
        self.part = self.base.with_suffix(".part.mp4")
        self.final = self.base.with_suffix(".mp4")
        self.frames_written = 0
        self.peak_area = 0.0
        self._peak_jpeg: bytes | None = None
        self._clock: float | None = None   # video timeline, for gap filling
        self._last_jpeg: bytes | None = None
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
               "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg", "-i", "pipe:0",
               "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-f", "mp4", str(self.part)]
        # Own session: Ctrl-C must not kill the encoder before we finish the clip.
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                                      start_new_session=True)
        self._err: list[bytes] = []
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        log.info("recording %s", self.final)

    def _drain_stderr(self) -> None:
        assert self._proc.stderr is not None
        for line in self._proc.stderr:
            self._err.append(line)

    def write(self, frame: Frame, area: float = 0.0) -> None:
        """Write a frame; repeat the previous one to fill gaps so timing stays real."""
        if area > self.peak_area or self._peak_jpeg is None:
            self.peak_area = max(area, self.peak_area)
            self._peak_jpeg = frame.jpeg
        step = 1.0 / self.fps
        if self._clock is None:
            self._clock = frame.ts
        # Fill capture gaps (max 2 s) with the previous frame.
        while self._last_jpeg is not None and frame.ts - self._clock > step * 1.5 \
                and frame.ts - self._clock < 2.0:
            self._put(self._last_jpeg)
            self._clock += step
        self._put(frame.jpeg)
        self._clock = max(self._clock + step, frame.ts)
        self._last_jpeg = frame.jpeg

    def _put(self, jpeg: bytes) -> None:
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write(jpeg)
            self.frames_written += 1
        except (BrokenPipeError, OSError):
            log.error("ffmpeg encoder pipe closed: %s", b"".join(self._err[-5:]).decode(errors="replace"))

    def close(self, end_ts: float, reason: str) -> Path | None:
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except OSError:
            pass
        try:
            rc = self._proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            rc = -1
        if rc != 0 or not self.part.exists():
            log.error("encoding failed (rc=%s): %s", rc, b"".join(self._err[-5:]).decode(errors="replace"))
            self.part.unlink(missing_ok=True)
            return None
        self.part.rename(self.final)
        if self._peak_jpeg:
            self._save_thumb(self._peak_jpeg)
        meta = {
            "start": datetime.fromtimestamp(self.start_ts).isoformat(timespec="seconds"),
            "end": datetime.fromtimestamp(end_ts).isoformat(timespec="seconds"),
            "duration_s": round(self.frames_written / self.fps, 1),
            "frames": self.frames_written,
            "peak_area": round(self.peak_area, 4),
            "end_reason": reason,
            "size_bytes": self.final.stat().st_size,
        }
        self.base.with_suffix(".json").write_text(json.dumps(meta, indent=1))
        log.info("saved %s (%.1fs, peak %.3f, %s)", self.final, meta["duration_s"],
                 self.peak_area, reason)
        return self.final

    def _save_thumb(self, jpeg: bytes) -> None:
        img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_REDUCED_COLOR_4)
        if img is not None:
            cv2.imwrite(str(self.base.with_suffix(".jpg")), img, [cv2.IMWRITE_JPEG_QUALITY, 80])


class EventRecorder:
    """State machine: idle -> recording -> (gap) -> idle.

    pre_roll seconds of buffered frames start each clip; recording continues
    while motion lasts and stops post_roll seconds after the last motion or at
    max_clip seconds. After a clip, new clips wait `gap` seconds (0 = start
    the next clip immediately; its pre-roll never overlaps the previous clip).
    """

    def __init__(self, clips_dir: Path, fps: float, pre_roll: float = 5.0,
                 post_roll: float = 10.0, max_clip: float = 300.0, gap: float = 0.0):
        self.clips_dir = clips_dir
        self.fps = fps
        self.pre_roll = pre_roll
        self.post_roll = post_roll
        self.max_clip = max_clip
        self.gap = gap
        self._writer: ClipWriter | None = None
        self._last_motion = 0.0
        self._clip_start = 0.0
        self._gap_until = 0.0
        self._last_end = 0.0

    @property
    def recording(self) -> bool:
        return self._writer is not None

    def on_frame(self, frame: Frame, motion: bool, area: float, pre_frames: list[Frame],
                 activity: bool = False) -> None:
        """motion starts a clip; while recording, activity (smaller movement) also
        extends it."""
        now = frame.ts
        if self._writer is None:
            if motion and now >= self._gap_until:
                pre = [f for f in pre_frames if f.ts >= now - self.pre_roll and f.ts > self._last_end
                       and f.seq < frame.seq]
                start_ts = pre[0].ts if pre else now
                self._writer = ClipWriter(self.clips_dir, start_ts, self.fps)
                for f in pre:
                    self._writer.write(f)
                self._clip_start = start_ts
                self._last_motion = now
            else:
                return
        if motion or activity:
            self._last_motion = now
        self._writer.write(frame, area)
        reason = None
        if now - self._last_motion >= self.post_roll:
            reason = "no-motion"
        elif now - self._clip_start >= self.max_clip:
            reason = "max-length"
        if reason:
            self.close(now, reason)

    def close(self, now: float | None = None, reason: str = "shutdown",
              wait: bool = False) -> None:
        if self._writer is None:
            return
        w, self._writer = self._writer, None
        now = now or time.time()
        self._gap_until = now + self.gap
        self._last_end = now
        if wait:
            w.close(now, reason)
        else:
            # Encoding finishes in the background so detection never blocks.
            threading.Thread(target=w.close, args=(now, reason), daemon=True).start()
