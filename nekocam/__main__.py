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
# 60 Hz mains (US): avoids flicker bands under indoor lights. Values: v4l2-ctl --list-ctrls-menus
DEFAULT_CTRLS = ["power_line_frequency=2"]


def _ctrl(s: str) -> tuple[str, int]:
    name, sep, value = s.partition("=")
    if not sep or not name.replace("_", "").isalnum():
        raise argparse.ArgumentTypeError(f"expected NAME=INT, got {s!r}")
    try:
        return name, int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected NAME=INT, got {s!r}") from None


def _link(s: str) -> tuple[str, str]:
    name, sep, url = s.partition("=")
    if not sep or not name or not url.startswith(("http://", "https://", "/")):
        raise argparse.ArgumentTypeError(f"expected NAME=URL, got {s!r}")
    return name, url


def main() -> None:
    ap = argparse.ArgumentParser(prog="nekocam")
    ap.add_argument("--source", default=DEFAULT_CAMERA, help="V4L2 device or video file")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=float, default=12.0)
    ap.add_argument("--ctrl", type=_ctrl, action="append", metavar="NAME=INT",
                    help=f"camera control, repeatable (default: {' '.join(DEFAULT_CTRLS)})")
    # Localhost only by default; exposure goes through `tailscale serve` later.
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--data-dir", default="data", help="clips are saved under DATA_DIR/clips")
    # Browsers share cookies across ports, so cameras on one host must share the login.
    ap.add_argument("--auth-dir", help="password and session key (default: DATA_DIR)")
    ap.add_argument("--name", default="nekocam", help="camera name shown on the pages")
    ap.add_argument("--link", type=_link, action="append", default=[], metavar="NAME=URL",
                    help="link to another camera's page, repeatable")
    ap.add_argument("--mask", help="ignore-mask PNG (white = ignore)")
    ap.add_argument("--area-threshold", type=float, default=MotionConfig.area_threshold)
    ap.add_argument("--pre-roll", type=float, default=5.0)
    ap.add_argument("--keep-threshold", type=float, default=MotionConfig.keep_threshold,
                    help="smaller changed area that keeps a running clip going")
    ap.add_argument("--post-roll", type=float, default=10.0)
    ap.add_argument("--max-clip", type=float, default=300.0)
    ap.add_argument("--gap", type=float, default=0.0)
    ap.add_argument("--retention-days", type=int, default=0,
                    help="delete clips older than this; 0 = no age limit (size limit only)")
    ap.add_argument("--max-gb", type=float, default=20.0)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ctrls = dict(args.ctrl if args.ctrl is not None else map(_ctrl, DEFAULT_CTRLS))
    source = FrameSource(args.source, args.width, args.height, args.fps, controls=ctrls)
    detector = MotionDetector(MotionConfig(area_threshold=args.area_threshold,
                                         keep_threshold=args.keep_threshold, mask_path=args.mask))
    data_dir = Path(args.data_dir)
    store = ClipStore(data_dir / "clips", args.retention_days, int(args.max_gb * 1024**3))
    store.start_cleanup_thread()
    auth = Auth(Path(args.auth_dir) if args.auth_dir else data_dir)
    if not auth.configured:
        logging.warning("no password set; run: .venv/bin/python -m nekocam.auth %s", auth.pw_file.parent)
    recorder = EventRecorder(store.dir, args.fps, args.pre_roll,
                             args.post_roll, args.max_clip, args.gap)
    pipeline = Pipeline(source, detector, recorder, args.pre_roll)
    # uvicorn re-raises SIGTERM after its own shutdown; turn it into SystemExit so
    # the finally block below still closes the clip being recorded (systemd stop).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    pipeline.start()
    source.start()
    try:
        # Live streams never end on their own; without a timeout uvicorn waits for
        # them until systemd SIGKILLs us (60 s) and the clip being recorded is lost.
        uvicorn.run(create_app(source, pipeline, store, auth, args.name, args.link), host=args.host, port=args.port,
                    log_level="info", timeout_graceful_shutdown=3)
    except KeyboardInterrupt:
        pass
    finally:
        source.stop()
        pipeline.stop()


if __name__ == "__main__":
    main()
