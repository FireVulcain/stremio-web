"""Static server for the web UI build, in the service process (launcher).

The desktop shell loads the UI from http://local.strem.io (hosts file:
127.0.0.1), an origin the streaming server already allows, so no NO_CORS and
no proxy are needed (see CUSTOM.md).

- listens on 127.0.0.1 only (HOST), port ui_port (80);
- answers only the Host ui_host (DNS rebinding: another name pointing at
  127.0.0.1 gets 403);
- never serves the service worker: a cached worker would keep serving an old
  build after an update;
- index.html is no-store, so a new build is picked up at the next start;
- GET and HEAD only.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.staticfiles import StaticFiles

log = logging.getLogger("autosync.ui")

BLOCKED = ("/service-worker.js", "/service-worker.js.map")

# Called once, at the first request of the page (launcher: startup timing).
first_page_hook: Callable[[], None] | None = None


def create_ui_app(root: str, host: str, port: int) -> Starlette:
    if not (Path(root) / "index.html").is_file():
        raise FileNotFoundError(f"no index.html in the UI folder {root}")
    allowed = {host.lower()} if port == 80 else {f"{host.lower()}:{port}"}
    if port == 80:
        allowed.add(f"{host.lower()}:80")
    app = Starlette()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host", "").lower() not in allowed:
            log.warning("UI refused: host %r", request.headers.get("host"))
            return PlainTextResponse("Host refusé", status_code=403)
        if request.method not in ("GET", "HEAD"):
            return PlainTextResponse("Méthode refusée", status_code=405)
        path = request.url.path
        if path in BLOCKED or path.startswith("/workbox-"):
            return PlainTextResponse("Introuvable", status_code=404)
        response = await call_next(request)
        if path in ("/", "/index.html"):
            response.headers["Cache-Control"] = "no-store"
            global first_page_hook
            hook, first_page_hook = first_page_hook, None
            if hook is not None:
                hook()
        return response

    app.mount("/", StaticFiles(directory=root, html=True), name="ui")
    return app
