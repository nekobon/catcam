"""Ties capture -> ring buffer -> motion detection -> event recorder together."""

import collections
import logging
import queue
import threading
import time

from .capture import Frame, FrameSource
from .motion import MotionDetector, MotionResult
from .recorder import EventRecorder

log = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, source: FrameSource, detector: MotionDetector,
                 recorder: EventRecorder, pre_roll: float):
        self.source = source
        self.detector = detector
        self.recorder = recorder
        self._ring: collections.deque[Frame] = collections.deque(
            maxlen=int(pre_roll * source.fps) + 2)
        self._q: queue.Queue[Frame] = queue.Queue(maxsize=int(source.fps * 3))
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="pipeline", daemon=True)
        self.dropped = 0
        self.last: MotionResult | None = None
        source.subscribe(self._enqueue)

    def _enqueue(self, frame: Frame) -> None:
        try:
            self._q.put_nowait(frame)
        except queue.Full:
            self.dropped += 1  # detection/encoding fell behind; never block capture

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self.recorder.close(reason="shutdown", wait=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                frame = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                res = self.detector.process(frame.jpeg, now=frame.ts)
                self.last = res
                for ev in res.events:
                    log.info("detector: %s", ev)
                self.recorder.on_frame(frame, res.motion, res.area, list(self._ring), res.activity)
            except Exception:
                log.exception("pipeline error")
            self._ring.append(frame)

    def status(self) -> dict:
        r = self.last
        return {
            "recording": self.recorder.recording,
            "motion": bool(r and r.motion),
            "area": round(r.area, 4) if r else None,
            "suppressed": bool(r and r.suppressed),
            "dropped_frames": self.dropped,
            "time": time.time(),
        }
