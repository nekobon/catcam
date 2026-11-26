"""Entry point: python -m nekocam [--source DEV_OR_FILE] [--host H] [--port P]"""

import argparse
import logging
import signal
import sys

from pathlib import Path

import uvicorn

from .auth import Auth
from .capture import FrameSource
from .motion import MotionConfig, MotionDetector
from .pipeline import Pipeline
from .recorder import EventRecorder
from .storage import ClipStore
from .web import create_app

DEFAULT_CAMERA = "/dev/v4l/by-id/usb-Arducam_Technology_Co.__Ltd._USB_Camera_SN0001-video-index0"


def main() -> None:
    ap = argparse.ArgumentParser(prog="nekocam")
    ap.add_argument("--source", default=DEFAULT_CAMERA, help="V4L2 device or video file")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=float, default=12.0)
    # Localhost only by default; exposure goes through `tailscale serve` later.
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--data-dir", default="data", help="clips are saved under DATA_DIR/clips")
    ap.add_argument("--mask", help="ignore-mask PNG (white = ignore)")
    ap.add_argument("--area-threshold", type=float, default=MotionConfig.area_threshold)
    ap.add_argument("--pre-roll", type=float, default=5.0)
    ap.add_argument("--post-roll", type=float, default=5.0)
    ap.add_argument("--max-clip", type=float, default=60.0)
    ap.add_argument("--gap", type=float, default=0.0)
    ap.add_argument("--retention-days", type=int, default=14)
    ap.add_argument("--max-gb", type=float, default=20.0)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    source = FrameSource(args.source, args.width, args.height, args.fps)
    detector = MotionDetector(MotionConfig(area_threshold=args.area_threshold, mask_path=args.mask))
    data_dir = Path(args.data_dir)
    store = ClipStore(data_dir / "clips", args.retention_days, int(args.max_gb * 1024**3))
    store.start_cleanup_thread()
    auth = Auth(data_dir)
    if not auth.configured:
        logging.warning("no password set; run: .venv/bin/python -m nekocam.auth %s", data_dir)
    recorder = EventRecorder(store.dir, args.fps, args.pre_roll,
                             args.post_roll, args.max_clip, args.gap)
    pipeline = Pipeline(source, detector, recorder, args.pre_roll)
    # uvicorn re-raises SIGTERM after its own shutdown; turn it into SystemExit so
    # the finally block below still closes the clip being recorded (systemd stop).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    pipeline.start()
    source.start()
    try:
        uvicorn.run(create_app(source, pipeline, store, auth), host=args.host, port=args.port, log_level="info")
    except KeyboardInterrupt:
        pass
    finally:
        source.stop()
        pipeline.stop()


if __name__ == "__main__":
    main()
