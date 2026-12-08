"""Web server: login, live page, MJPEG stream, clip list/playback/download, health."""

import asyncio
import time
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse

from .auth import COOKIE, SESSION_DAYS, Auth
from .capture import FrameSource
from .pipeline import Pipeline
from .storage import ClipStore

STATIC = Path(__file__).parent / "static"
BOUNDARY = "frame"
PUBLIC_PATHS = {"/login", "/manifest.webmanifest", "/icon.svg"}
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": ("default-src 'self'; img-src 'self'; media-src 'self'; "
                                "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                "frame-ancestors 'none'; form-action 'self'"),
}


def _page(name: str) -> HTMLResponse:
    return HTMLResponse((STATIC / name).read_text())


def create_app(source: FrameSource, pipeline: Pipeline | None, store: ClipStore,
               auth: Auth, name: str = "nekocam",
               links: list[tuple[str, str]] | None = None) -> FastAPI:
    info = {"name": name, "links": [{"name": n, "url": u} for n, u in links or []]}
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        path = request.url.path
        client = request.client.host if request.client else ""
        local_health = path == "/health" and client in ("127.0.0.1", "::1")
        if path in PUBLIC_PATHS or local_health or auth.valid_session(request.cookies.get(COOKIE)):
            response = await call_next(request)
        elif path.startswith("/api/") or path.endswith((".mjpg", ".jpg", ".mp4")) or path == "/health":
            response = Response(status_code=401)
        else:
            response = RedirectResponse("/login", status_code=303)
        response.headers.update(SECURITY_HEADERS)
        return response

    # -- login ------------------------------------------------------------------

    @app.get("/login")
    def login_page() -> HTMLResponse:
        if not auth.configured:
            return HTMLResponse("<p>No password set. On the server run: "
                                "<code>.venv/bin/python -m nekocam.auth</code></p>", status_code=503)
        return _page("login.html")

    @app.post("/login")
    async def login(request: Request) -> Response:
        client = request.client.host if request.client else ""
        if auth.blocked(client):
            return RedirectResponse("/login?e=locked", status_code=303)
        form = parse_qs((await request.body()).decode(errors="replace"))
        password = form.get("password", [""])[0]
        ok = await asyncio.to_thread(auth.check_password, password)
        if not ok:
            auth.failed(client)
            await asyncio.sleep(1)
            return RedirectResponse("/login?e=1", status_code=303)
        r = RedirectResponse("/", status_code=303)
        r.set_cookie(COOKIE, auth.make_session(), max_age=SESSION_DAYS * 86400,
                     httponly=True, samesite="lax", secure=request.url.scheme == "https")
        return r

    @app.post("/logout")
    def logout() -> Response:
        r = RedirectResponse("/login", status_code=303)
        r.delete_cookie(COOKIE)
        return r

    # -- live -------------------------------------------------------------------

    @app.get("/")
    def index() -> HTMLResponse:
        return _page("live.html")

    @app.get("/api/info")
    def api_info() -> dict:
        return info

    @app.get("/snapshot.jpg")
    def snapshot() -> Response:
        f = source.latest()
        if f is None:
            return Response(status_code=503)
        return Response(f.jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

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

    # -- clips ------------------------------------------------------------------

    @app.get("/events")
    def events_page() -> HTMLResponse:
        return _page("events.html")

    @app.get("/api/days")
    def api_days() -> list[dict]:
        return store.day_summary()

    @app.get("/api/clips/{day}")
    def api_clips(day: str) -> list[dict]:
        return store.clips(day)

    @app.get("/api/kept")
    def api_kept() -> list[dict]:
        return store.kept_clips()

    @app.post("/api/clips/{day}/{clip}/keep")
    async def api_keep(day: str, clip: str, request: Request) -> Response:
        # Cookie is SameSite=Lax, so other sites cannot send this POST with it.
        try:
            keep = (await request.json())["keep"]
        except (ValueError, KeyError, TypeError):
            return Response(status_code=400)
        if not isinstance(keep, bool):
            return Response(status_code=400)
        if not store.set_keep(day, clip, keep):
            return Response(status_code=404)
        return Response(status_code=204)

    @app.delete("/api/clips/{day}/{clip}")
    def api_delete(day: str, clip: str) -> Response:
        result = store.delete_clip(day, clip)
        return Response(status_code={"ok": 204, "missing": 404, "kept": 409}[result])

    @app.get("/clips/{day}/{clip}.mp4")
    def clip_mp4(day: str, clip: str, download: int = 0) -> Response:
        p = store.path(day, clip, "mp4")
        if p is None:
            return Response(status_code=404)
        # FileResponse handles HTTP Range requests (seeking on the phone).
        if download:
            return FileResponse(p, media_type="video/mp4",
                                filename=f"nekocam-{day}-{clip}.mp4")
        return FileResponse(p, media_type="video/mp4")

    @app.get("/clips/{day}/{clip}.jpg")
    def clip_thumb(day: str, clip: str) -> Response:
        p = store.path(day, clip, "jpg")
        if p is None:
            return Response(status_code=404)
        return FileResponse(p, media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=86400"})

    # -- home-screen shortcut ---------------------------------------------------

    @app.get("/manifest.webmanifest")
    def manifest() -> FileResponse:
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/icon.svg")
    def icon() -> FileResponse:
        return FileResponse(STATIC / "icon.svg", media_type="image/svg+xml")

    # -- health -----------------------------------------------------------------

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
