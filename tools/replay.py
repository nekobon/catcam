"""Run the motion detector over a video file as fast as possible and report.

Usage: .venv/bin/python tools/replay.py VIDEO [--fps 12] [--area-threshold X] [--mask PNG] [-v]

Prints detector events (global changes) and motion segments with timestamps,
so thresholds can be tuned on recorded footage without the camera.
"""

import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nekocam.capture import EOI, SOI  # noqa: E402
from nekocam.motion import MotionConfig, MotionDetector  # noqa: E402


def frames(path: str, fps: float):
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-nostdin", "-i", path,
                          "-vf", f"fps={fps},scale=1280:720", "-q:v", "4", "-f", "mjpeg", "pipe:1"],
                         stdout=subprocess.PIPE)
    assert p.stdout
    buf = bytearray()
    while chunk := p.stdout.read(1 << 16):
        buf += chunk
        while (a := buf.find(SOI)) >= 0 and (b := buf.find(EOI, a + 2)) >= 0:
            yield bytes(buf[a:b + 2])
            del buf[:b + 2]
    p.wait()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--fps", type=float, default=12.0)
    ap.add_argument("--area-threshold", type=float, default=MotionConfig.area_threshold)
    ap.add_argument("--mask")
    ap.add_argument("-v", "--verbose", action="store_true", help="print area every second")
    a = ap.parse_args()

    det = MotionDetector(MotionConfig(area_threshold=a.area_threshold, mask_path=a.mask))
    seg_start = None
    peak = 0.0
    n = 0
    for n, jpeg in enumerate(frames(a.video, a.fps)):
        t = n / a.fps
        r = det.process(jpeg, now=t)
        for ev in r.events:
            print(f"{t:7.1f}s  {ev}")
        if a.verbose and n % int(a.fps) == 0:
            print(f"{t:7.1f}s  area={r.area:.4f}{' SUPPRESSED' if r.suppressed else ''}")
        if r.motion:
            if seg_start is None:
                seg_start, peak = t, 0.0
            peak = max(peak, r.area)
        elif seg_start is not None:
            print(f"{seg_start:7.1f}s  MOTION until {t:.1f}s (peak area {peak:.3f})")
            seg_start = None
    if seg_start is not None:
        print(f"{seg_start:7.1f}s  MOTION until end (peak area {peak:.3f})")
    print(f"{n + 1} frames, {(n + 1) / a.fps:.1f}s")


if __name__ == "__main__":
    main()
