"""The web app, served from the same origin as the API: no CORS, one public URL.

Only "/" and "/assets/*" are claimed. There is deliberately no catch-all route: everything
else falls through to the API's 404s and to the MCP mount at /mcp.
"""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse, Response

from app.config import get_settings
from app.errors import AppError

router = APIRouter(include_in_schema=False)

_MISSING = """<!doctype html><meta charset="utf-8"><title>Twiggy</title>
<body style="font-family:system-ui;max-width:40rem;margin:4rem auto;line-height:1.5">
<h1>Twiggy API is running</h1>
<p>The web app is not built. Run <code>npm install &amp;&amp; npm run build</code> in
<code>web/</code>, or use <code>npm run dev</code> there for development.</p>
<p>MCP clients: <code>/mcp</code>. API: <code>/api</code> (docs at <code>/docs</code>).</p>
</body>"""


def _dist() -> Path:
    return get_settings().web_dist_dir


@router.get("/")
async def index() -> Response:
    page = _dist() / "index.html"
    if not page.is_file():
        return HTMLResponse(_MISSING)
    # Always revalidate the page; the hashed assets it points at can be cached forever.
    return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/assets/{path:path}")
async def asset(path: str) -> Response:
    root = (_dist() / "assets").resolve()
    file = (root / path).resolve()
    if not file.is_relative_to(root) or not file.is_file():
        raise AppError("NOT_FOUND", "Not found.", status=404)
    return FileResponse(file, headers={"Cache-Control": "public, max-age=31536000, immutable"})
