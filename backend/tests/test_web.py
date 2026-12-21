"""Phase 7: the web app is served from the API's origin without shadowing /api or /mcp."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.config import get_settings


@pytest.fixture
def dist(tmp_path: Path) -> Iterator[Path]:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Twiggy Genie</title>")
    (tmp_path / "assets" / "app-123.js").write_text("console.log('hi')")
    (tmp_path / "secret.txt").write_text("not served")
    settings = get_settings()
    original = settings.web_dist_dir
    settings.web_dist_dir = tmp_path
    yield tmp_path
    settings.web_dist_dir = original


async def test_root_serves_the_app(client: AsyncClient, dist: Path) -> None:
    r = await client.get("/")
    assert r.status_code == 200
    assert "Twiggy Genie" in r.text and r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-cache"

    r = await client.get("/assets/app-123.js")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]


@pytest.mark.parametrize(
    "path", ["/assets/missing.js", "/assets/../secret.txt", "/assets/%2e%2e/secret.txt"]
)
async def test_assets_stay_inside_the_build(client: AsyncClient, dist: Path, path: str) -> None:
    r = await client.get(path)
    assert r.status_code == 404
    assert "not served" not in r.text


async def test_api_mcp_and_unknown_paths_are_untouched(client: AsyncClient, dist: Path) -> None:
    assert (await client.get("/healthz")).status_code == 200
    r = await client.get("/api/me")
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REQUIRED"
    assert (await client.post("/mcp", json={})).status_code == 401
    r = await client.get("/profile")
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"


async def test_missing_build_shows_a_hint(client: AsyncClient, tmp_path: Path) -> None:
    settings = get_settings()
    original = settings.web_dist_dir
    settings.web_dist_dir = tmp_path / "nowhere"
    try:
        r = await client.get("/")
    finally:
        settings.web_dist_dir = original
    assert r.status_code == 200 and "npm run build" in r.text
