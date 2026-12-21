import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import get_settings
from app.domain.geo import CITY_CENTRES, LOCALITIES
from app.ratelimit import eval_limiter


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def eval_token(client: AsyncClient, **body: Any) -> str:
    body = {"diet": "veg", "allergens": [], "city": "Pune"} | body
    r = await client.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    token: str = r.json()["token"]
    return token


async def signup(client: AsyncClient, **extra: Any) -> dict[str, Any]:
    body = {
        "email": f"{uuid.uuid4().hex[:10]}@example.com",
        "password": "correct horse",
        "name": "Asha",
        "city": "Bengaluru",
        "locality": "Koramangala",
        "diet": "veg",
        "allergens": ["peanut"],
        "budget": 500,
    } | extra
    r = await client.post("/api/auth/signup", json=body)
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json() | {"email": body["email"], "password": body["password"]}
    return data


def error_code(r: Any) -> str:
    code: str = r.json()["error"]["code"]
    return code


# --- The contract: eval token -> /api/me ----------------------------------------------------


async def test_eval_token_is_accepted_by_me(client: AsyncClient) -> None:
    r = await client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 300},
    )
    assert r.status_code == 200
    token = r.json()["token"]
    assert token.startswith("twg_")

    me = await client.get("/api/me", headers=bearer(token))
    assert me.status_code == 200
    p = me.json()
    assert (p["diet"], p["allergens"], p["city"]) == ("veg", ["peanut"], "Bengaluru")
    assert (p["budget"], p["budget_display"], p["is_eval"]) == (300, "₹300", True)
    assert (p["lat"], p["lng"]) == CITY_CENTRES["Bengaluru"]


async def test_eval_token_normalises_words(client: AsyncClient) -> None:
    r = await client.post(
        "/api/eval/token",
        json={
            "diet": "Vegetarian",
            "allergens": "nuts; Shellfish, fish",
            "city": "bangalore",
            "unexpected": "ignored",
        },
    )
    assert r.status_code == 200, r.text
    p = r.json()["profile"]
    assert p["diet"] == "veg" and p["city"] == "Bengaluru"
    assert p["allergens"] == ["peanut", "shellfish", "tree_nut"]
    assert p["custom_allergens"] == ["fish"]  # kept, matched against dish names later
    assert p["budget"] is None


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"diet": "keto", "city": "Pune"}, "diet"),
        ({"diet": "veg", "city": "Goa"}, "city"),
        ({"diet": "veg", "city": "Pune", "allergens": ["<script>"]}, "allergens"),
        ({"diet": "veg", "city": "Pune", "budget": -5}, "budget"),
        ({"city": "Pune"}, "diet"),
    ],
)
async def test_eval_token_rejects_bad_profiles(
    client: AsyncClient, body: dict[str, Any], field: str
) -> None:
    r = await client.post("/api/eval/token", json=body)
    assert r.status_code == 422
    assert error_code(r) == "VALIDATION_ERROR"
    assert any(d["field"] == field for d in r.json()["error"]["details"])


async def test_eval_endpoint_can_be_disabled(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "eval_endpoint_enabled", False)
    r = await client.post("/api/eval/token", json={"diet": "veg", "city": "Pune"})
    assert r.status_code == 404


async def test_eval_endpoint_is_rate_limited(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(eval_limiter, "limit", 2)
    for _ in range(2):
        await eval_token(client)
    r = await client.post("/api/eval/token", json={"diet": "veg", "city": "Pune"})
    assert r.status_code == 429
    assert error_code(r) == "RATE_LIMITED"
    assert int(r.headers["Retry-After"]) >= 1


# --- Signup, login, logout ------------------------------------------------------------------


async def test_signup_login_logout(client: AsyncClient) -> None:
    acct = await signup(client)
    me = (await client.get("/api/me", headers=bearer(acct["token"]))).json()
    assert me["locality"] == "Koramangala"
    assert (me["lat"], me["lng"]) == LOCALITIES["Bengaluru"]["Koramangala"]

    dup = await client.post(
        "/api/auth/signup",
        json={
            "email": acct["email"].upper(),
            "password": "another pass",
            "city": "Pune",
            "diet": "veg",
        },
    )
    assert dup.status_code == 409 and error_code(dup) == "EMAIL_TAKEN"

    bad = await client.post(
        "/api/auth/login", json={"email": acct["email"], "password": "wrong password"}
    )
    unknown = await client.post(
        "/api/auth/login", json={"email": "nobody@example.com", "password": "wrong password"}
    )
    assert bad.status_code == unknown.status_code == 401
    assert error_code(bad) == error_code(unknown) == "INVALID_CREDENTIALS"

    ok = await client.post(
        "/api/auth/login", json={"email": acct["email"].upper(), "password": acct["password"]}
    )
    assert ok.status_code == 200
    token = ok.json()["token"]

    assert (await client.post("/api/auth/logout", headers=bearer(token))).status_code == 204
    after = await client.get("/api/me", headers=bearer(token))
    assert after.status_code == 401 and error_code(after) == "TOKEN_INVALID"
    # The other session is unaffected.
    assert (await client.get("/api/me", headers=bearer(acct["token"]))).status_code == 200


async def test_signup_rejects_short_password_and_bad_email(client: AsyncClient) -> None:
    base = {"city": "Pune", "diet": "veg"}
    short = await client.post(
        "/api/auth/signup", json=base | {"email": "a@example.com", "password": "short"}
    )
    bad_email = await client.post(
        "/api/auth/signup", json=base | {"email": "not-an-email", "password": "long enough"}
    )
    assert short.status_code == bad_email.status_code == 422


# --- Token checks ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({}, "AUTH_REQUIRED"),
        ({"Authorization": "Bearer twg_not_a_real_token"}, "TOKEN_INVALID"),
        ({"Authorization": "Basic dXNlcjpwYXNz"}, "AUTH_REQUIRED"),
    ],
)
async def test_me_requires_valid_token(
    client: AsyncClient, headers: dict[str, str], code: str
) -> None:
    r = await client.get("/api/me", headers=headers)
    assert r.status_code == 401
    assert error_code(r) == code
    assert r.headers["WWW-Authenticate"] == "Bearer"


async def test_expired_token_is_refused(client: AsyncClient, engine: AsyncEngine) -> None:
    token = await eval_token(client)
    me = (await client.get("/api/me", headers=bearer(token))).json()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE auth_tokens SET expires_at = now() - interval '1 second' WHERE user_id = :u"
            ),
            {"u": me["user_id"]},
        )
    r = await client.get("/api/me", headers=bearer(token))
    assert r.status_code == 401 and error_code(r) == "TOKEN_INVALID"


async def test_only_hashes_are_stored(client: AsyncClient, engine: AsyncEngine) -> None:
    token = await eval_token(client)
    async with engine.connect() as conn:
        found = await conn.scalar(
            text("SELECT count(*) FROM auth_tokens WHERE token_hash = :t"), {"t": token}
        )
    assert found == 0


async def test_eval_user_cannot_log_in_with_password(client: AsyncClient) -> None:
    r = await client.post("/api/auth/login", json={"email": "x@example.com", "password": ""})
    assert r.status_code == 401


# --- Profile edits --------------------------------------------------------------------------


async def test_patch_profile(client: AsyncClient) -> None:
    acct = await signup(client)
    h = bearer(acct["token"])

    r = await client.patch(
        "/api/me", headers=h, json={"diet": "jain", "allergens": ["dairy", "Gluten"]}
    )
    assert r.status_code == 200
    assert (r.json()["diet"], r.json()["allergens"]) == ("jain", ["dairy", "gluten"])

    # Moving city drops the old locality and uses the new city's centre.
    r = await client.patch("/api/me", headers=h, json={"city": "Mumbai"})
    p = r.json()
    assert (p["city"], p["locality"]) == ("Mumbai", "")
    assert (p["lat"], p["lng"]) == CITY_CENTRES["Mumbai"]

    # A locality named in the address is picked up.
    r = await client.patch("/api/me", headers=h, json={"address_line": "12 Hill Rd, Bandra West"})
    assert r.json()["locality"] == "Bandra"

    r = await client.patch("/api/me", headers=h, json={"clear_budget": True})
    assert r.json()["budget"] is None

    r = await client.patch("/api/me", headers=h, json={"is_eval": True})
    assert r.status_code == 422  # unknown fields are refused, not ignored


# --- MCP tokens -----------------------------------------------------------------------------


async def test_mcp_token_lifecycle(client: AsyncClient) -> None:
    acct = await signup(client)
    h = bearer(acct["token"])

    r = await client.post("/api/me/mcp-tokens", headers=h, json={"label": "Cursor"})
    assert r.status_code == 201
    created = r.json()
    assert created["kind"] == "mcp" and created["token"].startswith("twg_")

    assert (await client.get("/api/me", headers=bearer(created["token"]))).status_code == 200

    listed = (await client.get("/api/me/tokens", headers=h)).json()
    assert {t["label"] for t in listed} == {"Web session", "Cursor"}
    assert "token" not in listed[0] and "token_hash" not in listed[0]
    assert [t["current"] for t in listed if t["kind"] == "web"] == [True]

    r = await client.delete(f"/api/me/tokens/{created['id']}", headers=h)
    assert r.status_code == 204
    assert (await client.get("/api/me", headers=bearer(created["token"]))).status_code == 401
    again = await client.delete(f"/api/me/tokens/{created['id']}", headers=h)
    assert again.status_code == 404


# --- Isolation ------------------------------------------------------------------------------


async def test_users_cannot_see_or_touch_each_other(client: AsyncClient) -> None:
    a = await signup(client, name="A")
    b = await signup(client, name="B")
    ha, hb = bearer(a["token"]), bearer(b["token"])

    a_mcp = (await client.post("/api/me/mcp-tokens", headers=ha, json={})).json()

    # Each /api/me is the caller's own profile.
    assert (await client.get("/api/me", headers=ha)).json()["name"] == "A"
    assert (await client.get("/api/me", headers=hb)).json()["name"] == "B"

    # B sees only B's tokens and cannot revoke A's: same 404 as an unknown id.
    b_ids = {t["id"] for t in (await client.get("/api/me/tokens", headers=hb)).json()}
    assert a_mcp["id"] not in b_ids
    r = await client.delete(f"/api/me/tokens/{a_mcp['id']}", headers=hb)
    assert r.status_code == 404 and error_code(r) == "TOKEN_NOT_FOUND"
    assert (await client.get("/api/me", headers=bearer(a_mcp["token"]))).status_code == 200

    # B editing its profile leaves A unchanged.
    await client.patch("/api/me", headers=hb, json={"diet": "nonveg"})
    assert (await client.get("/api/me", headers=ha)).json()["diet"] == "veg"


# --- Misc -----------------------------------------------------------------------------------


async def test_cities_and_error_shape(client: AsyncClient) -> None:
    cities = (await client.get("/api/cities")).json()
    assert {c["name"] for c in cities} == set(CITY_CENTRES)
    r = await client.get("/api/nope")
    assert r.status_code == 404 and error_code(r) == "NOT_FOUND"
