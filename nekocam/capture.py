"""Frame capture via an ffmpeg subprocess.

The camera already delivers MJPEG, so ffmpeg copies the JPEG frames without
re-encoding (cheap on the Pi). A video file source is re-encoded to MJPEG and
played in real time, so detection can be tuned on recorded footage.
"""

import logging
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SOI = b"\xff\xd8"
EOI = b"\xff\xd9"


@dataclass
class Frame:
    seq: int
    ts: float
    jpeg: bytes


class FrameSource:
    """Runs ffmpeg in a background thread and keeps only the latest frame."""

    def __init__(self, source: str, width: int = 1280, height: int = 720,
                 fps: float = 12.0, loop_file: bool = True,
                 controls: dict[str, int] | None = None):
        self.source = source
        # V4L2 controls (v4l2-ctl names) applied before every ffmpeg start: the
        # camera forgets them when it is replugged or the Pi reboots.
        self.controls = controls or {}
        self.width = width
        self.height = height
        self.fps = fps
        self.loop_file = loop_file
        self._latest: Frame | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._seq = 0
        self.restarts = 0
        self._listeners: list = []

    def subscribe(self, callback) -> None:
        """Call callback(frame) from the capture thread for every accepted frame.

        Callbacks must be fast (e.g. put into a queue)."""
        self._listeners.append(callback)

    # -- public API -------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="capture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._kill()
        if self._thread:
            self._thread.join(timeout=5)

    def latest(self) -> Frame | None:
        with self._lock:
            return self._latest

    @property
    def is_file(self) -> bool:
        return not self.source.startswith("/dev/")

    # -- internals ----------------------------------------------------------

    def _cmd(self) -> list[str]:
        base = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
        if self.is_file:
            loop = ["-stream_loop", "-1"] if self.loop_file else []
            return base + ["-re", *loop, "-i", self.source,
                           "-vf", f"fps={self.fps},scale={self.width}:{self.height}",
                           "-q:v", "4", "-f", "mjpeg", "pipe:1"]
        return base + ["-f", "v4l2", "-input_format", "mjpeg",
                       "-video_size", f"{self.width}x{self.height}",
                       "-framerate", str(int(self.fps)),
                       "-i", self.source, "-c:v", "copy", "-f", "mjpeg", "pipe:1"]

    def _apply_controls(self) -> None:
        if self.is_file or not self.controls:
            return
        spec = ",".join(f"{k}={v}" for k, v in self.controls.items())
        try:
            r = subprocess.run(["v4l2-ctl", "-d", self.source, f"--set-ctrl={spec}"],
                               capture_output=True, text=True, timeout=5)
            if r.returncode:
                log.warning("v4l2-ctl failed (%s): %s", spec, r.stderr.strip()[-300:])
            else:
                log.info("camera controls set: %s", spec)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("could not set camera controls (%s): %s", spec, e)

    def _kill(self) -> None:
        p = self._proc
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()

    def _run(self) -> None:
        while not self._stop.is_set():
            if self.is_file and not Path(self.source).exists():
                log.error("source file not found: %s", self.source)
                return
            self._apply_controls()
            log.info("starting ffmpeg: %s", self.source)
            self._proc = subprocess.Popen(self._cmd(), stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, bufsize=0,
                                          start_new_session=True)  # Ctrl-C goes to us only
            try:
                self._read_frames(self._proc)
            except Exception:
                log.exception("capture error")
            self._kill()
            err = self._proc.stderr.read().decode(errors="replace").strip() if self._proc.stderr else ""
            if self._stop.is_set():
                break
            if self.is_file and not self.loop_file:
                log.info("file source finished")
                break
            self.restarts += 1
            log.warning("ffmpeg exited (%s); restarting in 2 s. %s",
                        self._proc.returncode, err[-500:])
            self._stop.wait(2)

    def _read_frames(self, proc: subprocess.Popen) -> None:
        """Split the MJPEG byte stream into JPEGs; throttle to the target fps."""
        assert proc.stdout is not None
        interval = 1.0 / self.fps
        next_due = 0.0
        buf = bytearray()
        while not self._stop.is_set():
            chunk = proc.stdout.read(65536)
            if not chunk:
                return
            buf += chunk
            while True:
                start = buf.find(SOI)
                if start < 0:
                    buf.clear()
                    break
                end = buf.find(EOI, start + 2)
                if end < 0:
                    if start:
                        del buf[:start]
                    break
                jpeg = bytes(buf[start:end + 2])
                del buf[:end + 2]
                now = time.monotonic()
                if now < next_due:
                    continue  # camera runs faster than we need; drop
                # Schedule-based pacing so e.g. 30 -> 12 fps averages correctly.
                next_due = max(next_due + interval, now - interval)
                self._seq += 1
                frame = Frame(self._seq, time.time(), jpeg)
                with self._lock:
                    self._latest = frame
                for cb in self._listeners:
                    try:
                        cb(frame)
                    except Exception:
                        log.exception("frame listener failed")
