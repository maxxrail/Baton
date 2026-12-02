"""Serve the built web app (`web/dist`) from the API, so one origin hosts everything.

In production (the Docker image) the widget, the demo store, the console and the API share an
origin: cookies, WebSockets and CSP `'self'` just work, and there's no CORS to configure. In
development Vite serves the app and proxies to the API instead, and `web/dist` may not exist;
then nothing is mounted.

Routes: a file that exists in `dist` is served as is (hashed `/assets/*` with a year-long
immutable cache); `/`, `/widget...` and `/console...` get `index.html` (the app routes on the
client); anything else is a 404. Paths are resolved and must stay inside `dist`.
"""

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

APP_ROUTES = ("widget", "console")
IMMUTABLE = "public, max-age=31536000, immutable"


def web_router(dist: Path) -> APIRouter | None:
    """The catch-all router for `dist`, or None when the app hasn't been built."""
    index = dist / "index.html"
    if not index.is_file():
        return None
    root = dist.resolve()
    router = APIRouter(include_in_schema=False)

    @router.get("/{path:path}")
    def serve(path: str) -> FileResponse:
        unsafe = path.startswith(("/", "\\")) or "\\" in path or ":" in path
        if path and not unsafe:
            candidate = (root / path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                headers = {"Cache-Control": IMMUTABLE} if path.startswith("assets/") else None
                return FileResponse(candidate, headers=headers)
        first = path.split("/", 1)[0]
        if path == "" or first in APP_ROUTES:
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        raise HTTPException(status_code=404, detail="not found")

    return router
