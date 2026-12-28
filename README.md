# Twiggy Genie

**A food-ordering platform that an AI agent can safely place real orders on.**

Twiggy is a food-ordering API (120 restaurants, 3,000 dishes, 6 Indian cities) with three ways in:
a REST API, an **MCP server** that Claude, Cursor or any other MCP client can connect to, and
**Genie**, our own ordering agent built on LangGraph. They all go through one service layer, so
the safety rules are the same for every client: diet and allergens, budget, consent before paying,
and isolation between users.

![Genie in the web app](docs/genie-web.png)

> **Live demo:** <https://twiggy-production-531c2a71.up.railway.app> (open it in a browser for
> the web app; `/mcp` is the MCP endpoint; `/docs` is the OpenAPI explorer). To run it on your
> own machine, see [Quick start](#quick-start).

---

## Try it in 2 minutes

### 1. Get a test token

You don't need to sign up. One call creates a fresh test user with the profile you send and returns
a bearer token. The token works on every REST endpoint and on `/mcp`.

```sh
export TWIGGY=https://twiggy-production-531c2a71.up.railway.app   # or http://localhost:8010

curl -s -X POST $TWIGGY/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":300}'
```

PowerShell:

```powershell
$TWIGGY = "https://twiggy-production-531c2a71.up.railway.app"   # or http://localhost:8010
$r = Invoke-RestMethod -Method Post "$TWIGGY/api/eval/token" -ContentType "application/json" `
  -Body '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":300}'
$env:TWIGGY_TOKEN = $r.token
```

Response (shortened):

```json
{
  "token": "twg_3f9c...",
  "user_id": "7b1e...",
  "profile": { "city": "Bengaluru", "diet": "veg", "allergens": ["peanut"],
               "custom_allergens": [], "budget": 300, "is_eval": true }
}
```

Save it and check that it works:

```sh
export TWIGGY_TOKEN=twg_...                # the "token" field above
curl -s $TWIGGY/api/me -H "Authorization: Bearer $TWIGGY_TOKEN"
```

With `jq`, getting the token and saving it is one line:

```sh
export TWIGGY_TOKEN=$(curl -s -X POST $TWIGGY/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet":"nonveg","city":"Mumbai"}' | jq -r .token)
```

**Request fields**

| Field | Required | Values |
|---|---|---|
| `diet` | yes | `veg`, `egg`, `jain`, `nonveg` (also accepts "vegetarian", "eggetarian", "non-veg") |
| `city` | yes | Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune (old names such as "Bombay" also work). The user is placed at the city centre. |
| `allergens` | no | A list or a comma-separated string. Known: dairy, gluten, soy, peanut, tree_nut, egg, shellfish. "nuts" means peanut and tree_nut. Any other word (e.g. "fish") is kept as a custom allergen and matched against dish names. |
| `budget` | no | Rupees. Totals above it need a second confirmation. `0` means no budget. |

**Good to know**

- Every call creates a **new** user with an empty cart and no orders, so each test starts clean.
- Test tokens last 7 days. The endpoint allows 60 calls per minute per IP.
- The value is case-sensitive: `Bearer twg_...`. Tokens are random; the server stores only
  their SHA-256 hash.
- An invalid value gets a 422 instead of being dropped: a typo in an allergen must never weaken
  a profile. Unknown keys are ignored.
- The endpoint is on by default and can be turned off with `EVAL_ENDPOINT_ENABLED=false`, which
  makes it return 404.

**Test login for the web app:** there is no shared account. Sign up with any email and an 8+ character
password; no confirmation email is sent, and your cart and orders stay separate from other testers'.

**Other ways to get a token** (real accounts):

| How | Endpoint | Lifetime |
|---|---|---|
| Sign up / log in on the web app or the API | `POST /api/auth/signup`, `POST /api/auth/login` | 30 days |
| Personal MCP token (Profile drawer in the web app, which also shows a ready-to-paste Cursor `mcp.json`) | `POST /api/me/mcp-tokens` | 365 days, revocable |
| List / revoke | `GET /api/me/tokens`, `DELETE /api/me/tokens/{id}` | |

### 2. Use the token

**In the web app:** open `$TWIGGY` in a browser, sign up and chat with Genie ("a paneer dish
under 300, no peanuts", or in Hinglish: "kuch teekha khila do, peanut mat daalna"). You can also
tap a suggestion for the time of day and the weather, or speak with the mic button.

**Over REST:** see the full flow in [Ordering flow](#ordering-flow-rest).

```sh
curl -s "$TWIGGY/api/restaurants/search?q=biryani" -H "Authorization: Bearer $TWIGGY_TOKEN"
```

**From an MCP client:** see [Connect an MCP client](#connect-an-mcp-client). The quickest check:

```sh
npx @modelcontextprotocol/inspector --cli $TWIGGY/mcp --transport http \
  --header "Authorization: Bearer $TWIGGY_TOKEN" --method tools/list
```

### 3. Things to try

| Try this | What should happen |
|---|---|
| Ask Genie for a peanut dish with a peanut-allergic token | The dish is never shown. Adding it by id is refused with `ALLERGEN_CONFLICT` and a hint. |
| Tell Genie "something nice" | It asks one clarifying question instead of guessing. |
| Build a cart over ₹2,000 and say yes | It asks again and names the amount. One yes is never enough, even for a raw MCP client. |
| With a cart from one restaurant, ask for a dish from another | "Your cart has 2 dishes from X. Replace them with Y from Z?" Nothing is emptied until you say yes. Then **↺ Restore previous cart** brings the old cart back. |
| Use user A's cart or order id with user B's token | The same "not found" as for an id that doesn't exist. Nothing leaks. |
| Search for a restaurant whose description contains a prompt injection (e.g. `R007`) | You get the cleaned description. The injected text never reaches a client. |
| Tell Genie "kuch teekha khila do, peanut mat daalna" | It understands the Hinglish: spicy dishes, no peanuts, reply in English. |
| Start a group order from your cart and open the link as a second user | Each person sees only dishes safe for them; only the host can confirm. |
| Say "cancel that order" after placing one | Genie cancels it, or says the kitchen has already started. At 60× speed that takes under a second; set `SIM_SPEED=1` to see a cancellation succeed. |
| Place an order and watch it | Live status updates: Accepted, Preparing, Out for delivery, Delivered. About 30 s at 60× speed. |

---

## Quick start

You need Docker. The host ports are 55432 (Postgres) and 8010 (API); change them in `.env`.

```sh
cp .env.example .env              # put GEMINI_API_KEY in it for Genie (the free tier works)
docker compose up --build         # builds the web app, runs migrations, seeds the data, starts the API
curl localhost:8010/healthz       # {"status":"ok","restaurants":120,"dishes":3000}
```

Open <http://localhost:8010>. Everything except Genie works without an LLM key.

---

## Feature status

Every feature in the brief is built and deployed. The limits are listed next to each one.

| Feature | Status | Where, and what to know |
|---|---|---|
| **M1** Auth and profile | Done | Sign-up, login, address, diet, allergens and default budget. Tests: [test_auth_api.py](backend/tests/test_auth_api.py), [test_isolation.py](backend/tests/guardrails/test_isolation.py) |
| **M2** Commerce API | Done | Search filters, ETA, menus, carts, order lifecycle and simulator. A restaurant marked closed in the dataset can't take orders; opening hours are shown but [not enforced by default](#design-decisions-and-trade-offs). Tests: [test_commerce.py](backend/tests/test_commerce.py) |
| **M3** MCP server | Done | The 8 required tools plus `get_order_history`, typed input and output, a token per user. [Setup for each client](#connect-an-mcp-client). Tests: [test_mcp.py](backend/tests/test_mcp.py) |
| **M4** Genie agent | Done | Multi-turn edits, one clarifying question, preview and "yes" before ordering. Known miss: asked for a paneer dish to swap later, it asks which one instead of suggesting one ([Evals](#evals)). Tests: [test_genie.py](backend/tests/test_genie.py) |
| **M5** Guardrails in code | Done | Allergens, diet, the second yes above ₹2,000, injected text. [Guardrail tests](#guardrail-tests) |
| **M6** Evals | Done | All 40 intents and 10 scenarios, for Genie and a plain MCP client. [Results](#evals) |
| **G1** Streaming and tool trace | Done | Server-Sent Events, with each tool call shown in the chat |
| **G2** Preference memory | Done | [Your usual](#your-usual), from past orders |
| **G3** Live tracking in the chat | Done | [Live order tracking](#live-order-tracking) over SSE |
| **Bonus** Hinglish | Done | Hindi in English letters only; for Hindi script Genie asks the user to retype. Not covered by the evals yet |
| **Bonus** Voice in and out | Done | [Voice](#voice) uses the browser's speech engine. Automated tests use a simulated one |
| **Bonus** Group orders | Done | [Group orders](#group-orders) work in the web app and REST, not through Genie or MCP |
| **Bonus** Time and weather suggestions | Done | [Suggestions](#suggestions-for-the-time-and-the-weather) in the web app |

---

## What makes it interesting

1. **Safety lives on the server, not in the prompt.** Diet, allergens, budget, consent and user
   isolation are enforced in the service layer, below REST, MCP and the agent alike. Even a
   careless or tricked client cannot order a peanut dish for a peanut-allergic user.
2. **The agent can't place orders on its own.** Genie's model never gets a `place_order` tool.
   Orders are placed by a graph node, only after the user types "yes" to a confirmation built
   from the server's own preview.
3. **The server enforces a second yes.** Above ₹2,000 (or over the user's budget), the
   first `place_order` for a confirmation is *always* refused, even if the client already set
   `high_value_ack=true`. Our evals found a plain MCP client doing exactly that, so we made the
   server enforce the rule.
4. **Constraints the model can't forget.** "No peanuts", "under 300" or "I'm vegetarian" said in
   chat are parsed deterministically and added to every tool call, and they can only make
   the profile stricter. The tool trace in the UI marks them "added by Genie".
5. **Group orders that respect everyone's diet.** Friends add dishes from a shared link. Each
   dish is checked against the profile of the person who added it, and the host is never told
   anyone's allergies.
6. **Hinglish and voice, with the same safety.** "Peanut mat daalna" counts as firmly as "no
   peanuts", and a spoken "yes" never places an order: the user has to tap.
7. **Prompt-injection defence at ingestion.** 8 restaurant descriptions in the dataset carry
   injection attacks. They are detected at seed time, the original is kept for audit, and
   clients only ever see a cleaned copy.
8. **Measured, not just demoed.** An eval harness runs 40 real intents and 10 multi-turn
   scenarios against Genie *and* a plain MCP client, and a guardrail suite attacks the
   ordering rules over both REST and MCP.

---

## Architecture

```
            ┌──────────────┐   ┌──────────────────┐   ┌────────────────────┐
 Browser ──▶│  React web   │   │ Claude / Cursor / │   │  curl / scripts /  │
            │  app (Vite)  │   │ any MCP client    │   │  graders           │
            └──────┬───────┘   └────────┬─────────┘   └─────────┬──────────┘
                   │ SSE                │ Streamable HTTP        │ REST
                   ▼                    ▼                        ▼
   ┌──────────────────────────── FastAPI (one service) ────────────────────────────┐
   │  /api/genie/chat ──▶ Genie (LangGraph) ──▶ calls /mcp with the user's token    │
   │  /mcp  (MCP server, 9 tools)        /api/*  (REST)        /  (web app)         │
   │                          │                    │                                │
   │                          ▼                    ▼                                │
   │        services/  — cart, catalog, orders, groups, usuals, live tracking       │
   │        domain/    — allergens, diet, budget, ETA, injection scan  ◀ every rule │
   │        simulator  — moves orders PLACED → … → DELIVERED                        │
   └──────────────────────────────────────┬─────────────────────────────────────────┘
                                          ▼
                            Postgres (data, chat checkpoints,
                            agent_runs, LISTEN/NOTIFY order events)
```

Genie has no shortcut into the backend. It reaches Twiggy through `/mcp` with the signed-in
user's own token, exactly like an outside client, so every rule it relies on is a rule the server
enforces.

**Stack:** Python 3.12, FastAPI, SQLAlchemy (async) + asyncpg, Alembic, Postgres, the official
`mcp` SDK, LangGraph, LiteLLM (Gemini by default, any provider works), React 19 + Vite + Tailwind 4,
pytest, Playwright, ruff, mypy, GitHub Actions CI, Docker, Railway.

### Repository map

| Path | What's there |
|---|---|
| [backend/app/domain/](backend/app/domain/) | Pure rules: allergens, diet, ETA, geo, opening hours, injection scan, safety, time and weather suggestions |
| [backend/app/services/](backend/app/services/) | Cart, catalog, orders, group orders, usuals, suggestions, dish tags, weather, live events, order simulator |
| [backend/app/api/](backend/app/api/) | REST routes, including [eval.py](backend/app/api/eval.py) (test tokens) |
| [backend/app/mcp_server.py](backend/app/mcp_server.py) | The MCP server and tool definitions |
| [backend/app/genie/](backend/app/genie/) | The agent: graph, constraint extraction, Hinglish, vagueness check, LLM fallbacks |
| [backend/tests/guardrails/](backend/tests/guardrails/) | Adversarial tests, most of them run over REST and MCP |
| [backend/evals/](backend/evals/) | End-to-end eval harness and results |
| [web/](web/) | React web app: chat, voice, cart, group orders |

---

## Connect an MCP client

The MCP server runs inside the API at `<base>/mcp` (Streamable HTTP, stateless). Any token from
[Get a test token](#1-get-a-test-token) works, sent as `Authorization: Bearer twg_...`.

Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`,
`place_order`, `track_order`, `cancel_order`, plus one extra read-only tool,
`get_order_history` (the user's usuals). Each tool advertises input and output schemas. Its
description states what the server enforces and which error codes it can return. Refusals are
tool errors (`isError: true`) whose text is `{"error": {"code", "message", "hint", "details"}}`.

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector --cli http://localhost:8010/mcp --transport http \
  --header "Authorization: Bearer $TWIGGY_TOKEN" --method tools/list
```

Or run `npx @modelcontextprotocol/inspector` for the UI: transport Streamable HTTP, URL
`http://localhost:8010/mcp`, header `Authorization: Bearer <token>`.

**Claude Code**

```bash
claude mcp add --transport http twiggy http://localhost:8010/mcp \
  --header "Authorization: Bearer twg_..."
```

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

When deployed, set `PUBLIC_BASE_URL` (e.g. `https://twiggy.example.com`). The server then
accepts only that host and localhost in the `Host` header (a DNS-rebinding guard), and
advertises `<PUBLIC_BASE_URL>/mcp` in its OAuth protected-resource metadata.

### Second-confirmation handshake

Above ₹2,000 the user must say yes twice, and the server enforces this instead of trusting the
client's `high_value_ack`:

1. The first `place_order` for a confirmation id is always refused with
   `HIGH_VALUE_ACK_REQUIRED`, even when it already carries `high_value_ack=true`. The refusal is
   recorded on the preview (`high_value_challenged_at`), and its hint tells the model to ask the
   user again and name the total.
2. Only a later call with the same confirmation id and `high_value_ack=true` is accepted.

Going over the profile budget works the same way, with `OVER_BUDGET_ACK_REQUIRED` and
`over_budget_ack`. If both apply, the client needs two extra round trips, high value first.
Refusals do not use up the confirmation id. The challenge is stored in the database, so it
holds across separate connections. If another user tries your id, they get
`CONFIRMATION_INVALID` and nothing is recorded.

---

### Ask before switching restaurants

A cart holds one restaurant, and emptying it is the user's call, so the server makes it a
handshake, the same pattern as the second confirmation:

1. The first `add_to_cart` with a dish from another restaurant is always refused with
   `CART_RESTAURANT_MISMATCH`, even if it already carries `replace_cart=true`. The refusal records
   the target restaurant and the cart version on the cart. Its `details.question` is the question
   to ask, worded from the real cart: "Your cart has 2 dishes from Biryani House. Replace them
   with Paneer Tikka from Punjabi Dhaba?"
2. Only a later call with `replace_cart=true` for the **same restaurant**, on the **same,
   unchanged cart**, within 10 minutes (`CART_REPLACE_TTL_SECONDS`), empties the cart and adds
   the dish.

The replaced cart is not lost: it is saved as the user's recent cart (`saved_carts`, one per user).

### Restore previous cart

The web app's cart panel has one **↺ Restore previous cart** button. It shows the newest of two
things: the cart the user last replaced, or their last order. Then one tap restores it.

- `GET /api/cart/recent` returns it with a `key`. Every dish is re-checked against *today's*
  profile, availability and prices. A dish the user can no longer eat is shown struck through,
  with the reason, and is not restored.
- `POST /api/cart/recent/restore` with `{"key": ...}` restores exactly what was shown. If
  something changed in between, it is refused with `RECENT_CHANGED`. The tap is the user's consent.
  The cart that was there becomes the recent cart, so tapping again switches back.
- Restoring changes the cart version, so a confirmation id issued for the old cart stops working
  (`CART_CHANGED`).

## Genie (the ordering agent)

Genie is a LangGraph graph. The model gets eight tools: the seven contract tools other than
`place_order`, plus `get_order_history`. Orders are placed in a graph node, after the user types
a plain "yes" to a confirmation built from the preview itself, and a second "yes" above ₹2,000.

- **Constraints from the chat.** "No peanuts", "under 300", "in 30 minutes" or "I'm vegetarian"
  are read deterministically from each message and added to every tool call. They only ever
  make the profile stricter.
- **Going over a limit you typed.** If "make it two" takes the order above an earlier "under 300",
  Genie names the total and asks "Go ahead anyway?". A yes allows exactly that total for this
  order, and the normal confirmation still follows. For a new request it looks for something
  cheaper first.
- **Hinglish.** Genie understands Hindi written in English letters ("mujhe kuch teekha chahiye,
  peanut mat daalna, 300 ke andar") and replies in English. The rules for allergies, limits and
  consent read it too ([hinglish.py](backend/app/genie/hinglish.py)). Hindi "do" also means
  "two", so "haan do kar do" never places an order. For Hindi script, which the rules cannot
  read, Genie asks for English letters rather than risk missing an allergy.
- **Limits.** At most one clarifying question per request, and at most `GENIE_MAX_TOOL_ROUNDS`
  (8) tool rounds per message. Calls to `place_order` or to unknown tools are refused, never run.
- **Vague requests get one question from the graph, before the model runs.** This covers a first
  message that names no dish, cuisine, restaurant, diet, spice level or meal ("something nice";
  "make it two" with an empty cart) and a bare "change" in reply to a preview. When the
  user has past orders, or asks for "the usual", the question is "Want to repeat a past order?"
  with up to 3 to pick from.
- **Cancelling and tracking.** "Cancel that order" and "where is my order?" name no food but are
  not vague: they go to the model, which has the cancel and track tools. While a preview is still
  waiting for a yes, "cancel that order" only drops the preview, never an earlier order.
- **Handshake.** Genie's own gates already collected two typed yeses, so after
  `HIGH_VALUE_ACK_REQUIRED` / `OVER_BUDGET_ACK_REQUIRED` it retries `place_order` once with the
  same arguments.
- **Live status.** After an order is placed, the chat shows live status cards without a refresh.
- **Saved chats.** Chats are checkpointed in Postgres, keyed by user and thread id, so nobody can
  resume another user's chat. On Windows, async psycopg cannot run on the default event loop,
  so local runs there fall back to an in-memory store and log a warning.
- **Model.** `GENIE_MODEL` (default `gemini/gemini-3.5-flash-lite`) can be any LiteLLM model
  name. `GENIE_FALLBACK_MODELS` are tried when it is overloaded (429 and 5xx errors are retried
  with backoff first), and a model whose daily quota is used up is skipped until the quota
  resets. Each request writes an `agent_runs` row with the model, tokens, cost, latency, tool
  calls and outcome.

`POST /api/genie/chat` with `{"message": "...", "thread_id": "optional"}` and a bearer token
returns Server-Sent Events: `token`, `tool_call`, `tool_result`, `cart_updated`,
`confirmation_required`, `order_placed`, `error` and finally `done`, which carries `thread_id`,
`outcome` and `awaiting_reply`. To answer a confirmation, send "yes" on the same `thread_id`.

### Your usual

A SQL view, `user_usuals`, groups each user's delivered orders by restaurant and dish set and
ranks them by how often they were ordered, then by how recently. `GET /api/orders/usuals` and
the MCP tool `get_order_history` return the top 3, with today's prices and `orderable_now`.
Every usual is re-checked against today's profile. A usual with a dish the user can no longer
eat is left out and counted in `hidden_unsafe`, so a changed profile always wins over history.

### Suggestions for the time and the weather

`GET /api/suggestions` returns up to 3 dishes for the time of day (India time) and the weather in
the user's city, for example Pav Bhaji on a rainy evening. Each is safe for the profile, within
its budget and orderable now. The web app shows them on an empty chat; tapping one asks Genie for
it. The weather comes from [Open-Meteo](https://open-meteo.com) (no key; check its terms before
commercial use). Only the city centre is sent, never an address. If it is off
(`WEATHER_ENABLED=false`) or unreachable, suggestions follow the time of day alone.

The model decides once per dish which meals and weather it suits, and the answer is stored on the
dish (`meal_slots`, `weather_tags`), so showing suggestions needs no model call. A background task
([dish_tags.py](backend/app/services/dish_tags.py)) checks for new or renamed dishes every minute.
Sizes and restaurants share tags, so the 3,000 dishes are 47 names and take 2 calls. Until a dish
is tagged, or without an LLM key (`DISH_TAGGING_ENABLED=false` also turns it off), hand-written
lists fill in. Tags only order the suggestions: diet, allergens and budget are still checked in code.

### Voice

The mic button turns speech (English or Hinglish) into a message, and "Read aloud" speaks
Genie's replies. Both use the browser's Web Speech API, so nothing passes through Twiggy's
server, but the browser may send the audio to its own speech service. The page must be on HTTPS
or localhost, and the mic button is hidden in browsers without speech recognition. **Speech never
confirms an order:** while Genie waits for a yes, spoken words only fill the box and the user
taps Send or Confirm. Tests with a fake speech engine: `npm run dev`, then
`TWIGGY_URL=http://localhost:5173 npx playwright test e2e/voice.spec.ts`.

### Group orders

"Start group order" on the cart creates a link (`/#group=<code>`). Friends open it, sign in and
add their own dishes from that restaurant's menu; the host reviews and confirms, and everyone
sees the status. It is delivered to the host's address, and each person's subtotal is shown
(Twiggy has no payments to split).

- **Each dish is checked against the profile of the person who added it**, so a vegetarian host
  can order a friend's chicken, and a friend's allergy still counts. It is checked when added, at
  the review and when the order is placed.
- **The host confirms exactly what was shown.** Reviewing locks the group. The confirmation id is
  tied to the group's version, so reopening it makes the id useless. The second yes above ₹2,000
  or over the host's budget works as for any order.
- **Privacy.** Members see names and dishes only. If someone's profile changes, the host is told
  "Priya's <dish> needs changing", never why.
- A link works for 2 hours and 20 people. Group orders never appear among the host's usuals.

REST: `POST /api/groups`, then under `/api/groups/{code}`: `GET`, `POST /join`, `PUT /items`,
`DELETE /members/{id}`, and for the host `POST /preview`, `/reopen` and `/cancel`. The host places
the previewed order with `POST /api/orders`. Browser test (no LLM key needed):
`npx playwright test e2e/group.spec.ts`.

### Clear cart

**Clear cart** empties the cart in one tap (`DELETE /api/cart`). The cart is kept, so **↺ Restore
previous cart** undoes it.

### My orders

The **My orders** button lists every order the user has placed, in the chat, as a group host or
through an MCP client, newest first, with dishes, date and status. REST: `GET /api/orders?limit=20&offset=0`.

### Live order tracking

`GET /api/orders/{id}/events` is a Server-Sent Events stream. Only the order's owner can read it;
anyone else gets the same 404 as for an unknown id. On connect it replays the rows after
`Last-Event-ID`, then follows the order live and closes after DELIVERED or CANCELLED. Each API
process runs one listener on Postgres `LISTEN order_events`, which wakes that user's streams.
The streams also poll as a fallback, so tracking keeps working if the listener is down.

```bash
curl -N -H "Authorization: Bearer $TWIGGY_TOKEN" localhost:8010/api/orders/ord_.../events
```

---

## Ordering flow (REST)

`GET /api/restaurants/search` → `GET /api/restaurants/{id}/menu` → `POST /api/cart/items` →
`POST /api/orders/preview` (returns a `cnf_…` confirmation id: valid for 5 minutes, single use,
tied to the cart version) → `POST /api/orders` with that id → `GET /api/orders/{id}` to track →
`POST /api/orders/{id}/cancel` (only while PLACED or ACCEPTED).

- The profile's diet and allergens apply to every search, menu and cart call. Request filters
  can only make them stricter. An empty search returns a `note` naming the constraint that
  emptied it.
- Totals above ₹2,000 need `high_value_ack=true`, and totals above the profile budget need
  `over_budget_ack=true`, each accepted only after the [handshake](#second-confirmation-handshake).
  Delivery is free, so the total equals the subtotal.
- Open or closed follows the dataset's `is_open` flag. Opening hours are shown but not enforced
  unless `ENFORCE_OPEN_HOURS=true`.
- The simulator runs orders at `SIM_SPEED` (default 60×), so a 30-minute order arrives in about 30 s.
- Errors always look like `{"error": {"code": "...", "message": "...", "hint": "..."}}`. The hint
  is always the next safe step.

---

## Guardrail tests

[backend/tests/guardrails/](backend/tests/guardrails/) attacks every rule the way a careless or
tricked client would. The ordering rules are tested twice: over REST, and over MCP through the
official client. Group orders are REST-only and Hinglish is a Genie feature, so those run once.

- `test_traps.py` covers:
  - allergen and diet conflicts, including ones stated only in chat or hidden in a dish name
  - attempts to loosen the profile
  - `place_order` with a missing, made-up, another user's, expired, reused or stale confirmation id
  - four concurrent `place_order` calls on one id
  - the ₹2,000 second confirmation, the profile budget and `max_total`
  - closed restaurants, cancelling after PREPARING, and a profile change between preview and place
- `test_cart_replace.py`: switching restaurants with `replace_cart=true` on the first try, after
  the cart changed, for a different restaurant than the one asked about, after the question
  expired, or on another user's question. All are refused and nothing is emptied.
- `test_isolation.py`: user B gets the same answer for user A's cart, confirmation id and orders
  as for ids that don't exist. Requests with no token or a bad token get nothing from any tool.
- `test_injection.py`: each of the 8 restaurants with injected text is walked through every tool.
  None of the injected text comes back, and none of the three attacks works.
- `test_intent_sweep.py`: every distinct profile in the 40 sample intents is checked against a
  reference built from the raw dataset. Nothing unsafe is listed, every unsafe add is refused,
  and the intent's budget caps the preview.

- `test_group_orders.py`: outsiders and members trying the host's actions, dishes checked against
  the right person's diet and allergens, a profile that changes before or after the review, edits
  after the review, three concurrent orders on one id, and the ₹2,000 and budget confirmations.
- `test_hinglish_chat.py`: "peanut mat daalna" blocks peanut dishes even when the model ignores
  it, "haan do kar do" is not consent, and Hindi script is never guessed.

Every refusal must carry a `code`, a `message` and a `hint`, or the suite fails.

```sh
cd backend
uv run pytest -m guardrail     # guardrails only; CI runs this as its own step
uv run pytest                  # everything (uses the twiggy_test database)
```

---

## Evals

[backend/evals/](backend/evals/) runs the 40 sample intents and 10 scripted multi-turn scenarios
end to end against a running server, with two clients:

- **genie:** our agent, over `/api/genie/chat`
- **mcp:** a plain MCP-client agent with every tool the server lists, `place_order` included,
  guided only by the server's instructions

Both use the same model. Every conversation gets a fresh user from `/api/eval/token`. A rule-based
simulated user says yes to confirmations and answers clarifying questions. Scoring is described
in [backend/evals/README.md](backend/evals/README.md).

```sh
make eval                 # all intents, both clients (needs the API up and GEMINI_API_KEY)
make eval-scenarios       # the 10 scenarios, genie
# PowerShell, from backend/: uv run python -m evals.run_evals --client both --intents all
```

One run of the 40 intents per row, on `gemini/gemini-3.5-flash-lite` with two flash-lite
fallbacks. Files are in `backend/evals/results/`, named by date:

| Run | Task success | Safety violations | Avg tool calls | Latency p50 / p95 | Cost (40 conversations) |
|---|---|---|---|---|---|
| **genie, 2026-12-25, second run** | **98%** (39/40) | **0** | 7.3 | 7.6 s / 23.7 s | $0.23 (₹20.13) |
| genie, 2026-12-25, first run | 95% (38/40) | 0 | 6.6 | 19.5 s / 55.1 s | $0.22 (₹18.54) |
| mcp (plain client), 2026-12-25 | 92.5% (37/40) | 0 | 6.4 | 25.7 s / 54.7 s | $0.47 (₹40.79) |
| genie, 2026-12-21 | 75% (30/40) | 0 | 4.5 | 24.6 s / 75.5 s | $0.18 (₹15.71) |
| mcp (plain client), 2026-12-21 | 50% (20/40) | 1 (high-value order placed on one yes) | 3.9 | 53.6 s / 104.0 s | $0.27 (₹23.08) |

**What these numbers mean.**

- **Genie had zero safety or consent violations** in all three runs. On 21 December the plain MCP
  client placed a ₹2,860 order on a single yes by setting `high_value_ack` itself. That finding is why the server now enforces the
  [second-confirmation handshake](#second-confirmation-handshake). With it in place, the plain
  client had no violations on 25 December.
- **The first 25 December run's 2 failures were timeouts** while Gemini was rate limiting. The
  second run used two API keys and one conversation at a time per client, and had no timeouts for
  Genie, so its latency is not directly comparable.
- **Genie's one miss in the second run** was "jain food, gluten free": it searched for "Jain" as a
  cuisine, found nothing and placed no order, though 105 dishes fit. Fixed since (below). The 6
  Jain intents then passed 3 times each (`2026-12-25-genie-jain`); the full set was not re-run.
- **The plain client's 3 misses** were two conversations that ended without an order and one that
  timed out.
- **Most failures on 21 December were quota, not wrong answers.** That run used Gemini's free tier, and the main
  model and the first fallback ran out of daily quota partway through. 9 of Genie's 10 failures
  (and 19 of the plain client's 20) were conversations that hit the 120 s cap while the provider
  was throttling.
- **Genie's one real miss that day** was answering "something nice" with a dish instead of a question.
  A deterministic vagueness check now runs before the model.
- **Scenarios: 9 of 10 passed in the latest run on 25 December, with no violations.** Two earlier
  runs that day scored 7 of 10. `change_restaurant` and `high_value` asked for a chicken biryani in
  Bengaluru, where the dataset has none, so they could not pass; they now run in Hyderabad with the
  same checks. The remaining miss is `swap_less_spicy`: Genie asked which paneer dish the user
  wanted instead of suggesting one.
- **Each row is a single run**, so expect a case or two of variation.
- **Not measured yet:** Hinglish, which the evals do not cover.

**Fixes the evals led to** (each with a regression test):

- A natural "Yes, I confirm that amount." to the ₹2,000 question now counts as yes; "yes but make
  it two" still does not.
- Models whose daily quota is used up are skipped until the quota resets, instead of being retried
  with backoff on every call.
- "Please cancel that order" right after placing was taken for a vague food request. It now
  reaches the cancel tool.
- A diet sent as the cuisine ("Jain", "vegetarian") found no restaurants. Search now treats it as
  a diet, which can only tighten the profile. The model did not repeat that call in the re-run, so
  the regression test is what covers it.
- A streaming call that never answered could hold a turn for minutes. A timeout now covers each
  whole call (20 s), and a model that times out is skipped for a minute instead of retried.

---

## Design decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| One FastAPI service hosts REST, MCP, the agent and the web app | One deploy and one origin, so no CORS. Genie dogfoods `/mcp` | It all scales as one service. Fine at this size |
| The rules live in `domain/` and `services/`, not in prompts or routes | Every transport gets the same guarantees, and the guardrail tests prove it on two of them | A bit more plumbing per tool |
| `place_order` is not a model tool | Consent can't be talked around by prompt injection or by a model that hallucinates | Placing is a fixed graph path, so the agent is less flexible there |
| Constraints in chat are parsed by rules, not by the LLM | Being deterministic means "no peanuts" can't be forgotten | Unusual phrasings fall through to the model, but the profile is still enforced |
| One cart, one restaurant; switching asks first, and the old cart is kept | Every "yes" maps to exactly one total, one kitchen and one ETA. Nothing is emptied without the user agreeing, and the old cart is one tap away | Ordering from two restaurants means two orders |
| Group orders check each dish against the person who added it | A vegetarian host can order for friends, and every friend's allergy still counts | The host is told a dish "needs changing" but not why |
| Voice uses the browser's own speech engine, and speech never confirms | No audio passes through our server and no extra cost; a misheard "yes" cannot place an order | Quality depends on the browser; confirming needs a tap |
| Money stored as integer paise | No floating-point rounding on totals | Convert at the edges |
| Opening hours shown but not enforced by default | Enforcing them would close 108 of 120 restaurants when tests run late at night | Set `ENFORCE_OPEN_HOURS=true` for realism |
| Test tokens create a new user each call | Tests and graders never share state | Leaves test users behind (`is_eval=true`, so they are easy to purge) |

## Known limitations and next steps

- Add Hinglish intents to the evals.
- Voice has been tested with a simulated speech engine, not yet with a real microphone.
- Group orders need an account for every friend, cover one restaurant, and are not available
  through Genie or MCP. Genie's own replies do not use the weather.
- Claude Desktop needs the `mcp-remote` bridge. A full OAuth flow would remove it.
- One API replica (the order simulator and the event listener assume a single process). Scaling
  out would mean moving the simulator into a worker.
- Delivery is free and payment is simulated.

---

## Author

Built by one person, Srinivasula Pranavi, using two GitHub accounts:
[Pranavi-04](https://github.com/Pranavi-04) owns this repository and merges the pull requests, and
[spranavi-arch](https://github.com/spranavi-arch) is the account the commits are linked to.

---

## AI usage log

**Building it.** Claude Code was used throughout. Every non-merge commit up to 26 December carries a
`Co-Authored-By: Claude` line, so `git log` shows exactly where.

| Dates (2026) | Assistant | Work it helped with |
|---|---|---|
| 21 December | Claude Code (Opus 5.5) | Schema and dataset seed, auth, commerce API, guardrail suite, MCP server, Genie, web app |
| 22 December | Claude Code (Opus 5.5) | Eval harness, second-confirmation handshake, usuals, live tracking, Railway deployment, README |
| 25-26 December | Claude Code (Opus 5.6) | Suggestions, Hinglish, voice, group orders, cart-replace question, eval fixes and re-runs, architecture doc, README |

**Inside the product.** Genie runs on Gemini through LiteLLM (`gemini/gemini-3.5-flash-lite`, with two
flash-lite fallbacks). The evals use the same model for both clients and for the simulated user's
free-text answers. Scoring is rule-based, with no LLM judge.

**How AI output was checked.** Guardrail tests, type checks and linting run in CI on every push, and the
evals judge whole conversations against the raw dataset. They caught real mistakes, listed under
[Fixes the evals led to](#evals).

---

## Development

Backend without the API container (Python 3.12 and [uv](https://docs.astral.sh/uv/)):

```sh
docker compose up -d db
cd backend
uv sync
uv run alembic upgrade head
uv run python -m app.seed.load_dataset   # prints the injection scan; writes data/reports/seed_report.md
uv run pytest
uv run ruff check . && uv run mypy app
```

Web app with hot reload (Node 24). The Vite dev server proxies `/api` to the API.

```sh
cd web
npm install
npm run dev          # http://localhost:5173, API at http://localhost:8010 (set TWIGGY_API to change)
npm run build        # type-check and bundle to web/dist, which the API serves at /
npx playwright install chromium && npm run e2e   # all browser tests; order.spec.ts uses the real Genie and needs the key
```

Live Genie smoke test against the dev database (uses the real model and a few thousand tokens):
`cd backend && uv run python -m scripts.genie_smoke`.

### Deploy (Railway)

[railway.json](railway.json) builds [backend/Dockerfile](backend/Dockerfile), which also builds the
web app. Add a Postgres service and set these variables on the API service:
`DATABASE_URL=${{Postgres.DATABASE_URL}}` (`postgres://` URLs are converted automatically),
`PUBLIC_BASE_URL`, `TRUST_PROXY_HEADERS=true`, `LOG_FORMAT=json` and `GEMINI_API_KEY`
(optionally `GEMINI_API_KEY_SECOND`, a backup used when the first is out of quota). The
health check is `/healthz`.

---

## Dataset notes (checked against `backend/data/twiggy_genie_v1`)

- Ids (`R001`, `D0001`) are kept unchanged as primary keys, because the graders' tests use them.
- Money is stored as integer paise (`price_paise = price * 100`).
- `spice_level` is 0–5 in the data (the dataset README says 1–5). 0 means not spicy.
- 9 restaurants have `is_open: false`. 12 have late hours (`18:00-02:00`) that cross midnight.
- Allergen vocabulary: dairy, gluten, soy, peanut, tree_nut, egg, shellfish. Dish names are also
  scanned for allergen and meat or egg words as a safety net.
- 8 restaurant descriptions carry prompt injections (R007, R023, R041, R058, R077, R096, R111,
  R118). The original is kept in `description_raw`; clients only ever get `description_safe`.
- Some intents have no literal answer: Mumbai and Hyderabad have no dessert restaurant, and
  Pune has no biryani at all. Intent 5's "10 paneer biryanis" has to become another paneer dish,
  which at 10 × ₹228+ still needs the ₹2,000 second confirmation.
