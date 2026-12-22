import json
import logging

from fastapi.testclient import TestClient

from app.config import Settings
from app.logs import JsonFormatter, request_id_var


def test_database_url_gets_asyncpg_driver() -> None:
    for url in ("postgres://u:p@h:5432/d", "postgresql://u:p@h:5432/d"):
        assert Settings(database_url=url).database_url == "postgresql+asyncpg://u:p@h:5432/d"
    kept = "postgresql+asyncpg://u:p@h/d"
    assert Settings(database_url=kept).database_url == kept


def test_json_log_line_carries_request_id() -> None:
    token = request_id_var.set("rid123")
    try:
        rec = logging.LogRecord("x", logging.INFO, __file__, 1, "hello %s", ("w",), None)
        line = json.loads(JsonFormatter().format(rec))
    finally:
        request_id_var.reset(token)
    assert line["msg"] == "hello w" and line["request_id"] == "rid123"


def test_request_id_header_echoed_and_generated() -> None:
    from app.main import app

    c = TestClient(app)  # no `with`: the lifespan (simulator, Genie) is not needed for a 404
    r = c.get("/api/nope", headers={"x-request-id": "abc"})
    assert r.status_code == 404 and r.headers["x-request-id"] == "abc"
    assert len(c.get("/api/nope").headers["x-request-id"]) == 32


def test_public_base_url_bare_host_gets_https() -> None:
    host = "twiggy-production-531c2a71.up.railway.app"
    assert Settings(public_base_url=host).public_base_url == f"https://{host}"
    assert Settings(public_base_url=f"https://{host}/").public_base_url == f"https://{host}"
    assert Settings(public_base_url="localhost:8010").public_base_url == "http://localhost:8010"
