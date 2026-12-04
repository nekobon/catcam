"""Motion detection on downscaled frames.

Pipeline: JPEG decoded at 1/4 size -> grayscale -> blur -> difference against a
running-average background -> fraction of changed pixels.

The IR-cut filter switch (day <-> night) and lights turning on/off change the
whole picture at once. Those are detected as "global changes": the background
is rebuilt and detection is suppressed for a few seconds.
"""

import logging
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

log = logging.getLogger(__name__)

# Frames are tiny (320x180); OpenCV's thread pool only adds overhead (and
# would compete with the encoder on the Pi's 4 cores).
cv2.setNumThreads(1)


@dataclass
class MotionConfig:
    pixel_threshold: int = 25        # per-pixel gray difference counted as "changed"
    # Three cats walking around peaked at 0.4% and were missed at 0.5% (2026-12-04).
    area_threshold: float = 0.002    # changed fraction of (unmasked) frame that counts as motion
    min_frames: int = 3              # consecutive motion frames needed to trigger
    # Hysteresis: once recording, smaller movement (a cat sitting and grooming,
    # mostly absorbed into the background) keeps the clip going. Quiet frames
    # measure ~0.0000, so this is well above noise.
    keep_threshold: float = 0.001
    bg_alpha: float = 0.05           # background adaptation speed per frame
    # Global change (IR switch, lights): the picture is split into a grid; it is
    # "global" when nearly all cells change in the SAME direction. A hand or cat
    # close to the lens changes only part of the grid, with mixed directions.
    grid: int = 4
    global_jump: float = 15.0        # per-cell channel change (0-255) vs previous frame
    global_bg: float = 25.0          # per-cell gray change vs background
    global_cells: float = 0.85       # fraction of cells that must change the same way
    suppress_s: float = 5.0          # ignore motion this long after a global change
    mask_path: str | None = None     # optional PNG; white = ignore


@dataclass
class MotionResult:
    motion: bool          # triggered (passed min_frames)
    activity: bool        # smaller movement for min_frames: keeps a recording going
    area: float           # changed fraction this frame
    suppressed: bool      # inside a post-global-change suppression window
    events: list[str] = field(default_factory=list)


class MotionDetector:
    def __init__(self, cfg: MotionConfig):
        self.cfg = cfg
        self._bg: np.ndarray | None = None
        self._prev_cells: np.ndarray | None = None
        self._suppress_until = 0.0
        self._streak = 0
        self._keep_streak = 0
        self._mask: np.ndarray | None = None   # 1 = use pixel, 0 = ignore
        self._mask_src: np.ndarray | None = None
        if cfg.mask_path:
            m = cv2.imread(cfg.mask_path, cv2.IMREAD_GRAYSCALE)
            if m is None:
                raise ValueError(f"cannot read mask: {cfg.mask_path}")
            self._mask_src = m
        self.last: MotionResult | None = None

    def _mask_for(self, shape) -> np.ndarray | None:
        if self._mask_src is None:
            return None
        if self._mask is None or self._mask.shape != shape:
            m = cv2.resize(self._mask_src, (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST)
            self._mask = (m < 128).astype(np.uint8)
        return self._mask

    def process(self, jpeg: bytes, now: float | None = None) -> MotionResult:
        now = time.monotonic() if now is None else now
        cfg = self.cfg
        small = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_REDUCED_COLOR_4)
        if small is None:
            return MotionResult(False, False, 0.0, True, ["decode-failed"])

        g = cfg.grid
        cells = cv2.resize(small, (g, g), interpolation=cv2.INTER_AREA).astype(np.float32)
        gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
        mask = self._mask_for(gray.shape)
        events: list[str] = []

        # Global change vs previous frame: IR switch / lights. Rebuild background, suppress.
        jump = 0.0
        if self._prev_cells is not None:
            jump = _uniform_fraction(cells - self._prev_cells, cfg.global_jump)
        self._prev_cells = cells
        if self._bg is None or jump >= cfg.global_cells:
            if self._bg is not None:
                events.append(f"global-jump {jump:.2f}")
            # Also on the first frame: the camera's auto-exposure is still settling.
            self._suppress_until = now + cfg.suppress_s
            self._bg = gray.astype(np.float32)
            self._streak = self._keep_streak = 0
            self.last = MotionResult(False, False, 0.0, True, events)
            return self.last

        diff = cv2.absdiff(gray, cv2.convertScaleAbs(self._bg))
        changed = (diff > cfg.pixel_threshold).astype(np.uint8)
        if mask is not None:
            changed &= mask
            total = max(int(mask.sum()), 1)
        else:
            total = changed.size
        area = float(changed.sum()) / total

        # Global change vs background (e.g. exposure drifting after a switch).
        bg_cells = cv2.resize(self._bg, (g, g), interpolation=cv2.INTER_AREA)
        gray_cells = cv2.resize(gray, (g, g), interpolation=cv2.INTER_AREA).astype(np.float32)
        bg_uniform = _uniform_fraction((gray_cells - bg_cells)[..., None], cfg.global_bg)
        if bg_uniform >= cfg.global_cells:
            events.append(f"global-bg {bg_uniform:.2f} area {area:.2f}")
            self._bg = gray.astype(np.float32)
            self._suppress_until = now + cfg.suppress_s
            self._streak = self._keep_streak = 0
            self.last = MotionResult(False, False, area, True, events)
            return self.last

        suppressed = now < self._suppress_until
        # Adapt faster while suppressed so auto-exposure settling is absorbed.
        alpha = 0.3 if suppressed else cfg.bg_alpha
        cv2.accumulateWeighted(gray.astype(np.float32), self._bg, alpha)

        if suppressed:
            self._streak = self._keep_streak = 0
        else:
            self._streak = self._streak + 1 if area >= cfg.area_threshold else 0
            self._keep_streak = self._keep_streak + 1 if area >= cfg.keep_threshold else 0
        motion = self._streak >= cfg.min_frames
        activity = self._keep_streak >= cfg.min_frames
        self.last = MotionResult(motion, activity, area, suppressed, events)
        return self.last


def _uniform_fraction(delta: np.ndarray, threshold: float) -> float:
    """Largest fraction of grid cells that changed by > threshold in the same
    direction, over any channel. delta has shape (rows, cols, channels)."""
    best = 0.0
    for c in range(delta.shape[-1]):
        d = delta[..., c]
        best = max(best, float((d > threshold).mean()), float((d < -threshold).mean()))
    return best
