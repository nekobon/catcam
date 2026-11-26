"""Web server: live page, MJPEG stream, snapshot, health."""

import asyncio
import time
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse, StreamingResponse

from .capture import FrameSource
from .pipeline import Pipeline

STATIC = Path(__file__).parent / "static"
BOUNDARY = "frame"


def create_app(source: FrameSource, pipeline: Pipeline | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (STATIC / "live.html").read_text()

    @app.get("/snapshot.jpg")
    def snapshot() -> Response:
        f = source.latest()
        if f is None:
            return Response(status_code=503)
        return Response(f.jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})

    @app.get("/stream.mjpg")
    async def stream() -> StreamingResponse:
        async def gen():
            last_seq = -1
            poll = 1.0 / source.fps / 2
            while True:
                f = source.latest()
                if f is not None and f.seq != last_seq:
                    last_seq = f.seq
                    yield (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                           f"Content-Length: {len(f.jpeg)}\r\n\r\n").encode() + f.jpeg + b"\r\n"
                await asyncio.sleep(poll)

        return StreamingResponse(
            gen(), media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}",
            headers={"Cache-Control": "no-store"})

    @app.get("/health")
    def health() -> dict:
        f = source.latest()
        age = None if f is None else round(time.time() - f.ts, 2)
        ok = age is not None and age < 5
        out = {"ok": ok, "last_frame_age_s": age, "frames": f.seq if f else 0,
               "ffmpeg_restarts": source.restarts}
        if pipeline:
            out["detector"] = pipeline.status()
        return out

    return app
