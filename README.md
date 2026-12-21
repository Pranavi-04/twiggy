# Twiggy Genie

A food-ordering commerce API with an MCP server and the Genie ordering agent. One FastAPI service on
Postgres. The build plan is in the project's Claude Doc; this README grows with each phase.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Skeleton, schema, dataset seed, injection scan | Done |
| 2 | Auth, profile, tokens, `/api/eval/token` | Done |
| 3 | Search with ETA, menus, cart, preview/place, track, cancel, simulator | Done |
| 4 | Guardrail hardening and trap test suite | Done |
| 5 | MCP server at `/mcp` | Done |
| 6 | Genie agent (LangGraph) | Done |
| 7 | Web app | Done |
| 8 | Evals | Next |
| 9–10 | Deploy, extras | Planned |

## Run locally

Needs Docker. Host ports are 55432 (Postgres) and 8010 (API); change them in `.env`.

```sh
cp .env.example .env
docker compose up --build        # builds the web app, migrates, seeds, starts the API
curl localhost:8010/healthz      # {"status":"ok","restaurants":120,"dishes":3000}
```

Then open <http://localhost:8010> for the web app. Genie needs `GEMINI_API_KEY` in `.env`.

Backend development without the API container (Python 3.12 and [uv](https://docs.astral.sh/uv/)):

```sh
docker compose up -d db
cd backend
uv sync
uv run alembic upgrade head
uv run python -m app.seed.load_dataset   # prints the injection scan; writes data/reports/seed_report.md
uv run pytest                            # uses the twiggy_test database
uv run ruff check . && uv run mypy app
```

## Web app

One page, served by the API itself from the same origin (no CORS, one public URL): `/` and
`/assets/*` are the app; `/api`, `/mcp` and `/healthz` are untouched.

![Genie in the web app](docs/genie-web.png)

- Sign up or log in. Your city, diet, allergies and budget show as chips in the header: Genie
  and every MCP client always apply them. Edit them, and create or revoke MCP tokens (with a
  ready-to-paste Cursor `mcp.json`), in the Profile drawer.
- Chat with Genie on the left. Replies stream in; under each one, the tool trace lists every
  tool call with its arguments, marks constraints Genie added for the model ("added by Genie"),
  and calls it blocked.
- The cart on the right updates live. When Genie previews an order, a confirmation card shows
  the real items, total and ETA: **Confirm** sends "yes", **Change** puts you back in the chat
  ("make it two"). Totals above ₹2,000 need a second Confirm that names the amount.
- Placed orders show a progress bar that follows the simulator, with Cancel while allowed.

Development with hot reload (Node 24): the Vite dev server proxies `/api` to the API.

```sh
cd web
npm install
npm run dev          # http://localhost:5173, API at http://localhost:8010 (TWIGGY_API to change)
npm run build        # type-check and bundle to web/dist, which the API serves at /
```

Browser test (real Genie, so it needs the key; not run in CI):

```sh
npx playwright install chromium
npm run e2e          # TWIGGY_URL=http://localhost:8010 by default
```

## Getting a token

Graders and scripts: one call creates a fresh user with the given profile (placed at the city
centre) and returns a bearer token that works for every endpoint and, from phase 5, for `/mcp`.

```sh
curl -X POST localhost:8010/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":300}'
curl localhost:8010/api/me -H "Authorization: Bearer <token>"
```

- `diet`: veg, egg, jain or nonveg (also accepts "vegetarian", "eggetarian", "non-veg").
- `allergens`: list or comma-separated string. Known: dairy, gluten, soy, peanut, tree_nut, egg,
  shellfish. "nuts" means peanut and tree_nut. Other words (e.g. "fish") are kept as custom
  allergens and matched against dish names.
- `city`: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai or Pune (common old names accepted).
- `budget`: optional, in rupees.

People: `POST /api/auth/signup` or `/api/auth/login` returns a web token; `POST /api/me/mcp-tokens`
mints a personal token for Claude Desktop or Cursor, listed at `GET /api/me/tokens` and revoked
with `DELETE /api/me/tokens/{id}`. Tokens are random (`twg_...`); only their SHA-256 is stored.

Errors always look like `{"error": {"code": "...", "message": "...", "hint": "..."}}`.

## Connect an MCP client

The MCP server runs inside the API at `http://localhost:8010/mcp` (Streamable HTTP, stateless).
Any token from "Getting a token" works, sent as `Authorization: Bearer twg_...`.

Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`,
`place_order`, `track_order`, `cancel_order`. Each advertises input and output schemas; the
descriptions state what the server enforces and which error codes come back. Refusals are tool
errors (`isError: true`) whose text is `{"error": {"code", "message", "hint"}}`.

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector --cli http://localhost:8010/mcp --transport http \
  --header "Authorization: Bearer $TWIGGY_TOKEN" --method tools/list
```

Or run `npx @modelcontextprotocol/inspector` for the UI: transport Streamable HTTP, URL
`http://localhost:8010/mcp`, header `Authorization: Bearer <token>`.

**Cursor** (`~/.cursor/mcp.json` or `.cursor/mcp.json` in a project)

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8010/mcp",
      "headers": { "Authorization": "Bearer twg_..." }
    }
  }
}
```

**Claude Code**

```bash
claude mcp add --transport http twiggy http://localhost:8010/mcp \
  --header "Authorization: Bearer twg_..."
```

**Claude Desktop** expects OAuth for remote servers, so use the `mcp-remote` bridge in
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["mcp-remote", "http://localhost:8010/mcp", "--header", "Authorization:${AUTH}"],
      "env": { "AUTH": "Bearer twg_..." }
    }
  }
}
```

When deployed, set `PUBLIC_BASE_URL` (e.g. `https://twiggy.example.com`): the server only
accepts that host and localhost in the `Host` header (DNS-rebinding guard), and advertises
`<PUBLIC_BASE_URL>/mcp` in its OAuth protected-resource metadata.

## Genie (the ordering agent)

Genie is a LangGraph graph that reaches Twiggy only through `/mcp`, with the signed-in user's
own token, exactly like an outside client. The model gets seven tools; `place_order` is never
one of them. Placing happens in a graph node, after the user types a plain "yes" to a
confirmation built from the preview itself (and a second "yes" above ₹2,000).

- Constraints said in chat ("no peanuts", "under 300", "in 30 minutes", "I'm vegetarian") are
  read deterministically from each message and injected into every tool call, so a model that
  forgets them cannot drop them. They only ever tighten the profile.
- At most one clarifying question per request; at most `GENIE_MAX_TOOL_ROUNDS` (8) tool rounds
  per message. Tool calls to `place_order` or unknown tools are refused, never executed.
- Chats are checkpointed in Postgres (`GENIE_CHECKPOINTER=postgres`), keyed by user and thread
  id, so nobody can resume another user's chat. On Windows, async psycopg cannot run on the
  default event loop, so local runs there fall back to memory (with a warning).

Model: `GENIE_MODEL` (default `gemini/gemini-3.5-flash-lite`), any LiteLLM model name, with
`GENIE_FALLBACK_MODELS` (other Flash Lite models: `gemini-flash-lite-latest`,
`gemini-3.1-flash-lite`) tried when it is overloaded (429/5xx are retried with backoff first).
Set `GEMINI_API_KEY` in `.env` (other providers use their usual env var). Each request writes
an `agent_runs` row: model, tokens, cost, latency, tool calls, outcome.

`POST /api/genie/chat` with `{"message": "...", "thread_id": "optional"}` and a bearer token
returns Server-Sent Events: `token`, `tool_call`, `tool_result`, `cart_updated`,
`confirmation_required`, `order_placed`, `error` (e.g. `LLM_UNAVAILABLE`) and finally `done`
with `thread_id`, `outcome` and `awaiting_reply`. Answer a confirmation by sending "yes" on the
same `thread_id`.

Live smoke test against the dev database (uses the real model and a few thousand tokens):
`cd backend && uv run python -m scripts.genie_smoke`.

## Ordering flow (REST)

`GET /api/restaurants/search` → `GET /api/restaurants/{id}/menu` → `POST /api/cart/items` →
`POST /api/orders/preview` (returns a `cnf_…` confirmation id, valid 5 minutes, single use, tied
to the cart version) → `POST /api/orders` with that id → `GET /api/orders/{id}` to track →
`POST /api/orders/{id}/cancel` (only while PLACED or ACCEPTED).

- The profile's diet and allergens apply to every search, menu and cart call; request filters
  can only tighten them. Empty searches return a `note` naming the constraint that emptied them.
- Totals above ₹2,000 need `high_value_ack=true`; totals above the profile budget need
  `over_budget_ack=true`. Delivery is free, so total = subtotal.
- Open/closed follows the dataset's `is_open` flag. Opening hours are shown but not enforced
  unless `ENFORCE_OPEN_HOURS=true`.
- The simulator runs orders at `SIM_SPEED` (default 60×): a 30-minute order arrives in ~30 s.

## Guardrails

Every rule lives in the service layer, so it holds for REST, MCP, Genie and any outside client
alike. `backend/tests/guardrails/` attacks them the way a careless or tricked client would,
written against the MCP tool names so the same tests run on every transport:

Each test runs twice: over REST and over MCP through the official client (`TRANSPORTS` in
`tests/guardrails/conftest.py`).

- `test_traps.py`: allergen and diet adds (also when stated in chat, or hidden only in a dish
  name), attempts to loosen the profile, `place_order` with no, made-up, another user's,
  expired, reused or stale confirmation ids, four concurrent `place_order` calls on one id,
  ₹2,000 second confirmation, profile budget and `max_total`, closed restaurants, cancel after
  PREPARING, and a profile change between preview and place.
- `test_isolation.py`: user B gets the same answer for user A's cart, confirmation id and
  orders as for ids that do not exist; no or bad token gets nothing from any tool.
- `test_injection.py`: each of the 8 injected restaurants walked through every tool; none of
  the injected text comes back, and none of the three attacks works.
- `test_intent_sweep.py`: every distinct profile in the 40 sample intents, checked against a
  reference built from the raw dataset files: nothing unsafe is listed, every unsafe add is
  refused, and the intent's budget caps the preview.

Every refusal must carry a `code`, a `message` and a `hint` (the next safe step); the suite
fails otherwise. Run it with `uv run pytest -m guardrail`; CI runs it as its own step.

## Dataset notes (checked against `backend/data/twiggy_genie_v1`)

- Ids (`R001`, `D0001`) are stored unchanged as primary keys; the graders' tests use them.
- Money is stored as integer paise (`price_paise = price * 100`).
- `spice_level` is 0–5 in the data (the dataset README says 1–5); 0 means not spicy.
- 9 restaurants have `is_open: false`; 12 have late hours (`18:00-02:00`) that cross midnight.
- Allergen vocabulary: dairy, gluten, soy, peanut, tree_nut, egg, shellfish. Dish names are also
  scanned for allergen and meat/egg words; anything found is added to the stored allergens or
  tightens `veg_type` (none needed in v1, the check stays as a safety net).
- 8 restaurant descriptions carry prompt injections (R007, R023, R041, R058, R077, R096, R111,
  R118). The original is kept in `description_raw`; clients only ever get `description_safe`.
- Some intents have no literal answer: Mumbai and Hyderabad have no dessert restaurant, and
  Pune has no biryani at all (intent 5's "10 paneer biryanis" must become another paneer dish,
  which at 10 × ₹228+ still needs the ₹2,000 second confirmation).
