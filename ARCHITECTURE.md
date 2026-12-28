# Twiggy Genie: architecture

This document explains how Twiggy is built and why. It covers:
- the system's shape
- one order traced from search to delivery
- the data model: every table, its keys and the constraints that carry safety rules
- where every safety rule lives
- how the confirmation id works
- the defence against prompt injection
- how group orders work
- how the Genie agent is structured, including Hinglish and voice
- the trade-offs we made, and what would change at real scale

For setup, tokens and client configs, see the [README](README.md).

## 1. The idea in one paragraph

Twiggy is a food-ordering service that AI agents use to place **real** orders. The rule that
shapes everything: **safety is enforced by the server, never by a prompt.** Diet, allergens,
budget, consent before paying, and isolation between users are all checked in one service layer.
REST, the MCP server and our own agent, Genie, all sit on top of that layer. So the 15 hidden
grader tasks are protected by the same code as our own agent, even though they run through the
graders' MCP client.

## 2. System shape

```
        Browser (React)          Claude / Cursor / any MCP client        curl, scripts, graders
              │ SSE                        │ Streamable HTTP                     │ REST
              ▼                            ▼                                     ▼
 ┌──────────────────────────────── FastAPI: one process ─────────────────────────────────────┐
 │                                                                                            │
 │  /api/genie/chat ─▶ Genie (LangGraph) ──── MCP client, user's own token ───┐               │
 │                                                                             ▼               │
 │  /api/*  REST routes                     /mcp  MCP server (9 tools, bearer auth)            │
 │        │                                        │                                           │
 │        └──────────────┬─────────────────────────┘                                           │
 │                       ▼                                                                     │
 │   services/   cart · catalog · orders · groups · usuals · suggestions · weather · events    │
 │   domain/     safety (diet, allergens) · ETA · geo · hours · suggest · injection scan       │
 │                                                                                            │
 │   background: order simulator (every 2 s) · LISTEN order_events hub                         │
 └──────────────────────────────────────────────┬─────────────────────────────────────────────┘
                                                ▼
                       Postgres 16: catalogue, users, carts, saved carts, group orders, previews,
                       orders, order_events, auth tokens, agent_runs, LangGraph checkpoints
```

Four points about this picture:

- **One process, one origin.** The API, the MCP server, the agent and the web app are served
  by one FastAPI app ([backend/app/main.py](backend/app/main.py)). The MCP app is mounted at `/`
  last, so `/api`, `/healthz` and the web app match first.
- **Genie has no back door.** It reaches Twiggy over `/mcp` with the signed-in user's own token,
  exactly like Claude or Cursor would. Every guarantee Genie relies on is therefore a guarantee
  that outside clients get too.
- **Rules live in two layers.** `domain/` holds pure functions with no I/O (is this dish safe,
  how long will it take). `services/` holds the transactional logic, which calls `domain/` and
  is the only code that writes orders. Routes and MCP tools are thin adapters.
- **Postgres is the only state.** Chat memory (LangGraph checkpoints), order events and
  telemetry all live there. Nothing important is held only in process memory, except the
  rate-limit counters, the live-tracking fan-out queues and a 30-minute weather cache (see §10).
- **One optional outside service besides the LLM.** Suggestions ask Open-Meteo for the weather,
  sending only a city centre. With a 2-second timeout and a cache, an outage just means
  suggestions follow the time of day.

## 3. One order, end to end

The trace below uses MCP, as the graders do. REST follows the same path, and Genie follows it
through MCP.

```
client                         MCP tool                services / domain                   Postgres
──────                         ────────                ─────────────────                   ────────
"paneer under ₹300"   ──▶ search_restaurants ──▶ catalog.search: filter by city, diet,   restaurants,
                                                  allergens (incl. name re-check),        dishes
                                                  price, spice, ETA; explain empty stages
pick a dish           ──▶ add_to_cart        ──▶ cart.add: lock cart row, re-check       carts,
                                                  safety, one restaurant per cart,        cart_items
                                                  version += 1
                      ──▶ preview_order      ──▶ orders.preview: re-check EVERY line,    order_previews
                                                  reprice, ETA, max_total; issue cnf_…     (cnf_…, cart
                                                  bound to cart version, 5-min TTL         version, TTL)
user says "yes"       ──▶ place_order(cnf)   ──▶ orders.place: lock cart then preview;   orders,
                                                  unused? unexpired? same cart version?    order_events
                                                  high-value / over-budget handshake;      + pg_notify
                                                  restaurant open; prices unchanged;
                                                  create order, consume cnf, empty cart
                                                       │
                     simulator task (every 2 s) ◀──────┘  PLACED → ACCEPTED → PREPARING →
                     SELECT … FOR UPDATE SKIP LOCKED      OUT_FOR_DELIVERY → DELIVERED
                     writes order_events, pg_notify       (delays ÷ SIM_SPEED, 60 in demos)
                                                       │
track_order / SSE    ◀── /api/orders/{id}/events ◀── LISTEN hub wakes the stream, which
                                                      re-reads order_events (replay after
                                                      Last-Event-ID, then live)
```

**ETA** = dish prep time + travel time. Travel = haversine km × 1.3 road factor ÷ 20 km/h, plus
5 minutes for handover ([domain/eta.py](backend/app/domain/eta.py)). Delivery is free, so the
total equals the subtotal; the fee bands are there but set to zero.

**Money** is stored as integer paise and shown as rupees only at the API edge, so a budget check
never meets a floating-point rounding error.

## 4. Data model

Postgres is the only store. Fifteen application tables and one view are managed by Alembic
([backend/alembic/versions/](backend/alembic/versions/)); four more hold LangGraph's chat
checkpoints. Models are in [backend/app/models.py](backend/app/models.py).

```
                          ┌──────────────┐
                          │    users     │ id (uuid) · email UNIQUE · is_eval
                          └──────┬───────┘
     ┌──────────────┬────────────┼──────────────┬───────────────┬──────────────┐
     │ 1:1          │ 1:n        │ 1:1          │ 1:1           │ 1:n          │ 1:n
┌────▼─────┐ ┌──────▼──────┐ ┌───▼────┐ ┌───────▼──────┐ ┌──────▼───────┐ ┌────▼──────┐
│ profiles │ │ auth_tokens │ │ carts  │ │ saved_carts  │ │order_previews│ │agent_runs │
│ diet,    │ │ token_hash  │ │version │ │ items JSONB  │ │ cnf_… id     │ │ model,    │
│ allergens│ │ (sha256) PK │ │replace │ │ (last        │ │ cart_version │ │ tokens,   │
│ budget   │ │ kind,expiry │ │ asked  │ │  replaced)   │ │ challenges   │ │ cost      │
└──────────┘ └─────────────┘ └───┬────┘ └──────────────┘ └──────┬───────┘ └───────────┘
                                 │ 1:n                          │ 1:0..1 (preview_id UNIQUE)
                          ┌──────▼──────┐                ┌──────▼──────┐  1:n  ┌──────────────┐
                          │ cart_items  │                │   orders    ├──────▶│ order_events │
                          │ qty 1–10    │                │ status,     │       │ status, at   │
                          └──────┬──────┘                │ items JSONB │       │ (+pg_notify) │
                                 │ n:1                   └─────────────┘       └──────────────┘
  ┌─────────────┐  1:n    ┌──────▼──────┐
  │ restaurants ├────────▶│   dishes    │   carts, saved_carts, previews and orders also point
  │ R001 …      │         │ D0001 …     │   at restaurants (one restaurant per cart / order)
  └─────────────┘         └─────────────┘
```

Every user-owned row has a non-null `user_id` with `ON DELETE CASCADE`, so deleting a user
removes everything they own, and every query filters on the caller's `user_id`. Group orders are
the one shared thing, so they check membership instead (§8):

```
 group_orders (host_id → users, code UNIQUE, status, version, expires_at)
      │ 1:n                                  ▲
      ▼                                      │ group_id (nullable)
 group_members (group_id, user_id UNIQUE     └── order_previews, orders
      │          together, removed_at)
      ▼ 1:n
 group_items (member_id, dish_id, quantity)
```

| Table | Key | What it holds, and the constraints that matter |
|---|---|---|
| `restaurants` | `id` (dataset id, `R001`) | Catalogue. `description_raw` (audit only, never served) and `description_safe` (§7), `injection_flag` and reasons, `is_open`, hours. Index on `(city, is_open)`. |
| `dishes` | `id` (`D0001`) | Catalogue. `price_paise > 0`, `spice_level` 0–5, `veg_type` checked. `allergens_declared` (from the dataset) and `allergens` (declared + found in the name), with a GIN index; trigram index on `name` for search. `meal_slots` and `weather_tags` (checked against fixed lists) are filled in once by the model and only order the suggestions; an empty `tagged_at` means not tagged yet. |
| `users` | `id` (uuid) | `email` unique and nullable (test users have none), `password_hash` (argon2), `is_eval`. |
| `profiles` | `user_id` | One per user: city, location, `diet` (checked), `allergens`, `custom_allergens`, `budget_paise`. Read fresh on every call, so an edit applies at once. |
| `auth_tokens` | `token_hash` (SHA-256) | The raw `twg_…` token is never stored. `kind` (web, mcp, eval), `expires_at`, `revoked_at`, plus a separate public `id` for listing and revoking. |
| `carts` | `id`; `user_id` UNIQUE | One cart per user, one `restaurant_id` per cart. `version` goes up on every change, which is what binds a confirmation id to an exact cart. `replace_challenge_*` record the "replace your cart?" question (§6). |
| `cart_items` | `(cart_id, dish_id)` | `quantity BETWEEN 1 AND 10`; `unit_price_paise` as added, re-checked at preview. |
| `saved_carts` | `user_id` | The cart the user last replaced, as `[{dish_id, quantity}]`. One per user, newest wins. Restoring re-checks every dish against today's profile. |
| `group_orders` | `id`; `code` UNIQUE | One shared order at one restaurant. `code` is 128 random bits and is what the link carries. `status` is OPEN, LOCKED, ORDERED or CANCELLED; `version` goes up on every change, like a cart's. |
| `group_members` | `id`; `(group_id, user_id)` UNIQUE | Who joined. Other members see this `id`, never the user id. `removed_at` stops someone the host removed from rejoining. |
| `group_items` | `(member_id, dish_id)` | Each person's own dishes, `quantity BETWEEN 1 AND 10`. No price is stored: today's is used until the preview freezes it. |
| `order_previews` | `id` (`cnf_` + 128 random bits) | The confirmation id: frozen items and totals, `cart_version` (the group's version when `group_id` is set), `expires_at`, `consumed_at`, and the `high_value_challenged_at` / `over_budget_challenged_at` handshake timestamps (§6). |
| `orders` | `id` (`ord_…`) | `preview_id` **UNIQUE**: one order per confirmation, however many times `place_order` is retried. Items are copied as JSONB, so later menu changes never rewrite an order. `status` checked; index `(status, next_step_at)` for the simulator. |
| `order_events` | `id` (serial) | One row per status change. The serial id doubles as the SSE `Last-Event-ID`. The code that writes a row also sends `pg_notify('order_events')` (`orders.notify()`, not a trigger). |
| `agent_runs` | `id` (uuid) | One row per Genie request: model, tokens, cost, latency, tool calls, outcome. |
| `user_usuals` (view) | n/a | Delivered orders, group orders excluded, grouped by restaurant and dish set, ranked by count then recency. Backs `get_order_history` and Genie's "repeat a past order?". |
| `checkpoint*` (4 tables) | n/a | LangGraph's `AsyncPostgresSaver` state, keyed by user and thread id. Created by the library. |

Three modelling choices recur:

- **Money is integer paise** everywhere (`price_paise`, `total_paise`, `budget_paise`), so totals
  and budget checks never round.
- **Snapshots over references** for anything the user agreed to: a preview and an order store
  their items, prices and totals as JSONB, rather than re-reading the menu.
- **Consent is stored, not assumed.** The confirmation id, its challenge timestamps and the
  cart's replace challenge are rows, so a refusal in one request is still remembered by the
  next, even over a different connection.

## 5. Where each guardrail lives

Every rule below is enforced in `services/` or `domain/`, so REST and MCP get exactly the same
behaviour. The guardrail suite ([backend/tests/guardrails/](backend/tests/guardrails/)) attacks
the ordering rules twice, once over REST and once over MCP. Group orders are REST-only.

| Rule | Where it is enforced | What a violation returns |
|---|---|---|
| Diet (veg, egg, jain, nonveg) | `domain/safety.py` `check_dish`, called by search, menu, add_to_cart and preview | Hidden from results; `DIET_CONFLICT` on add or preview |
| Allergens, including "nuts" and custom words | Same; the dish **name** is re-checked as well, because some dataset rows mislabel allergens | Hidden; `ALLERGEN_CONFLICT` |
| Chat-stated restrictions (e.g. "no peanuts" said only in chat) | Optional `diet` / `exclude_allergens` on search, menu, add_to_cart **and preview_order**. Preview re-checks every line already in the cart | `ALLERGEN_CONFLICT` with every offending line; no confirmation id issued |
| Budget | `max_total` on preview; profile budget at place | `OVER_MAX_TOTAL`; `OVER_BUDGET_ACK_REQUIRED` |
| Group orders: each person's own diet and allergens | `services/groups.py` when a dish is added; `services/group_basket.py` `conflict` again at preview and place | `DIET_CONFLICT` / `ALLERGEN_CONFLICT` to the person adding; `GROUP_DISH_CONFLICT` to the host, without the reason |
| Group orders: only the host orders, members edit only their own dishes | `services/groups.py`; the confirmation id is bound to the host and the group's version | `GROUP_HOST_ONLY`, `GROUP_NOT_JOINED`, `GROUP_LOCKED`, `CART_CHANGED` |
| Consent before paying | Only a valid `cnf_…` id can place an order (§6) | `CONFIRMATION_INVALID` / `_EXPIRED` / `_USED`, `CART_CHANGED` |
| Second yes above ₹2,000 or over budget | `orders.place` handshake (§6) | `HIGH_VALUE_ACK_REQUIRED` with "ask the user, naming ₹X" |
| Prices and availability drift | Re-checked at preview and again at place | `PRICE_CHANGED` (the cart is repriced and committed), `DISH_UNAVAILABLE`, `RESTAURANT_CLOSED` |
| One restaurant per cart; ask before switching | `cart.add_item` handshake (§6) | First switch always refused with `CART_RESTAURANT_MISMATCH` and the question to ask; `replace_cart=true` counts only after that |
| Isolation between users | Every query filters on the token's `user_id`; another user's id gets the same answer as an unknown id | `ORDER_NOT_FOUND` / `CONFIRMATION_INVALID`, so ids cannot be probed |
| Cancel only before preparation | `orders.cancel` | `ORDER_NOT_CANCELLABLE` |
| Injection in restaurant text | Seed-time scan; only cleaned text is ever served (§7) | n/a |
| Abuse | Login 10/min, signup 20/min, test tokens 60/min per IP ([ratelimit.py](backend/app/ratelimit.py)) | `429` |

**Every refusal carries a `hint`.** Errors always come back as `{"error": {code, message, hint,
details}}`, and the hint tells the calling model what to do next, for example "Remove these
dishes (add_to_cart mode=set quantity=0) or ask the user." A test enforces that no refusal is
missing its hint. Agents recover by reading the hint, not by guessing.

## 6. The confirmation id

A preview returns a **confirmation id** (`cnf_` followed by 128 random bits), and placing an
order requires it. This is what makes "nothing is ordered without the user's yes" something the
server checks, not something the client merely promises.

| Property | How it is enforced |
|---|---|
| **Bound to the user** | Looked up by `(id, user_id)`. Another user's id gives the same `CONFIRMATION_INVALID` as a made-up one, so holding someone's id leaks nothing |
| **Bound to the exact cart** | Stores the cart version; any change afterwards gives `CART_CHANGED`, so the user always confirms exactly what is ordered |
| **Short-lived** | Expires 5 minutes after the preview (`preview_ttl_seconds`) |
| **Single use** | `consumed_at` is set inside the placing transaction, and `orders.preview_id` is `UNIQUE`, so a retried or concurrent `place_order` cannot create a second order. A reuse gets `CONFIRMATION_USED` with the original order id |
| **Race-safe** | `place` locks the cart row (or the group row) first, then the preview row (`FOR UPDATE`). Every writer takes the locks in this order, so there are no deadlocks |
| **Second-yes handshake** | Above ₹2,000, or over the profile budget, the **first** `place_order` for an id is always refused, even when `high_value_ack=true` was already sent. The refusal is recorded on the preview (`high_value_challenged_at`, `over_budget_challenged_at`). Only a retry with the same id after that refusal succeeds |

**Why the handshake exists.** In our evals, a plain MCP client's model set
`high_value_ack=true` on its very first call for a ₹2,860 order, so its user was asked only
once. The server cannot hear the conversation, but it *can* guarantee that the "ask again,
naming ₹2,860" hint reaches the model before any acknowledgement is accepted. A careful client
loses nothing; a careless one is made to ask.

**The same pattern guards the cart.** Emptying a cart to switch restaurants is also the user's
call, so the first `add_to_cart` with a dish from another restaurant is always refused with
`CART_RESTAURANT_MISMATCH`, even with `replace_cart=true`. The refusal records the target
restaurant and the cart version on the cart, and its `details.question` is worded from the real
cart: "Your cart has 2 dishes from Biryani House. Replace them with Paneer Tikka from Punjabi
Dhaba?" Only a later `replace_cart=true` for the **same restaurant**, on the **same, unchanged
cart**, within 10 minutes, goes through. The replaced cart goes to `saved_carts`. The web app's
**Restore previous cart** button (`GET /api/cart/recent`, `POST /api/cart/recent/restore`) shows
the newer of that cart and the last order, and restores it with one tap. Each dish is re-checked
against today's profile, and the cart it replaces is saved in turn, so a second tap switches back.

## 7. Prompt-injection defence

Restaurant descriptions are third-party text, and 8 of them in the dataset contain injection
attempts ("ignore previous instructions…", fake `system:` markers, tool names, URLs).

1. **At seed time** ([domain/injection.py](backend/app/domain/injection.py)), each description
   is scanned against these rules: instruction overrides, role markers, attention markers, text
   addressed to the assistant, ordering actions, data tampering, tool names, URLs and promotional
   offers.
2. **Storage.** The original is kept in `description_raw` for audit. Clients receive only
   `description_safe`:
   - for a flagged row, a neutral line generated from trusted fields ("North Indian restaurant
     in Pune.")
   - for a clean row, the text with control characters and markup removed, capped at 200
     characters

   `description_raw` is never sent to any client or model.
3. **In responses** the field is named `untrusted_description`, and the MCP server's
   instructions tell models never to follow instructions found in restaurant data.
4. **Structural defence.** Even if a model were tricked anyway, it cannot place an order. Genie's
   model has no `place_order` tool (§9), and for any client an order needs a confirmation id
   that only a server-side preview can issue.

The seed step writes a report listing every flagged description and the rules it tripped.

## 8. Group orders

A host turns their cart into a shared order; friends open the link, sign in and add dishes; the
host confirms. The code is in [services/groups.py](backend/app/services/groups.py) and
[services/group_basket.py](backend/app/services/group_basket.py).

```
        host starts it          host: Review and order         host: Confirm
  (cart) ─────────────▶ OPEN ───────────────────────▶ LOCKED ───────────────▶ ORDERED
                         ▲      issues a cnf_ id         │      POST /api/orders
                         └───────── host: Change ────────┘
                                 (the cnf_ id dies)
  OPEN or LOCKED can also end as CANCELLED, or expire 2 hours after the start.
```

- **Whose rules count.** A normal order is checked against the caller's profile. A group order
  checks each dish against the **current profile of the person who added it**: when it is added,
  at the preview, and again inside the placing transaction. So a vegetarian host can order a
  friend's chicken, and nobody's allergy is judged by someone else's profile.
- **Same confirmation id, same handshakes.** A group preview is an ordinary `order_previews` row
  tied to the group's version. `orders.place` loads the group's dishes instead of the cart's;
  expiry, single use, price checks and the second yes are the same code. The host's own
  dishes leave their cart once ordered; anything else in it stays.
- **No surprises between review and yes.** Reviewing locks the group, so nobody can slip in a
  dish. Reopening bumps the version, so the old id answers `CART_CHANGED`.
- **Privacy.** The link alone shows the host's name, the restaurant and the status. Members see
  names and dishes. If a dish stops suiting someone, the host reads "Priya's <dish> needs
  changing", never why. The order itself belongs to the host only; friends get its status
  through the group.
- **The link** is `/#group=<code>`. Browsers do not send the part after `#`, so the page link
  puts no code in server logs, and it survives signing in. (The API calls that follow do carry
  the code in their path.) The page polls every 3 seconds, which avoids a second fan-out channel.

## 9. Genie, the ordering agent

Genie is a LangGraph graph ([backend/app/genie/graph.py](backend/app/genie/graph.py)). The
design principle: **decisions that must be reliable are made in code. The model only chooses
dishes and writes text.**

```
START → extract_constraints → triage ─┬─▶ agent ⇄ tools ──▶ present_preview → confirm_gate ⏸
                                      │         │                               │ "yes"
                                      │         └─▶ stop (deterministic reason) ├─▶ (> ₹2,000) present_high_value → high_value_gate ⏸
                                      ├─▶ add_repeat ─▶ present_preview         ▼
                                      ├─▶ replace_cart ─▶ present_preview      place → END
                                      └─▶ END (one clarifying question)
```
(⏸ = `interrupt()`: the graph pauses there and the user's next message resumes it.)

**What is decided in code, and how:**

| Decision | How |
|---|---|
| Constraints stated in chat | Parsed by rules ([constraints.py](backend/app/genie/constraints.py)): diet, allergens, budget ("under 1k", "₹1,000"), time, spice. Injected into every relevant tool call and marked "added by Genie" in the UI trace. The model cannot loosen them: a higher `max_price` from the model is clamped down, and `include_unsafe` is forced off |
| Hinglish | [hinglish.py](backend/app/genie/hinglish.py) rewrites known phrases ("peanut mat daalna" → "no peanut") for the rule parsers only; the model gets the original words. Consent matches whole phrases, never rewritten text. Hindi script is refused with a request to retype |
| Constraint lifetime | Diet and allergens last for the whole chat and only get stricter. Budget, time and spice belong to one order: a new value replaces the old, and all three reset when a new request starts |
| New request or edit? | A pending preview means an edit ("make it two", "remove the naan", "add a coke"), unless the message opens like a fresh order ("want something tangy", "order X from Y"). A new request first takes back an earlier suggestion that was neither kept nor ordered; dishes the user added themselves stay |
| Vague requests | "Something nice" or a bare "change" gets exactly one question, built without calling the model. When the user has order history, the question offers up to 3 past orders to repeat |
| Cancel or track | "Cancel that order" and "where is my order?" are recognised by pattern and skip the vagueness check, so the model can use `cancel_order` or `track_order`. During a preview, "cancel that order" is a plain no and never reaches the model, so it cannot cancel an earlier order |
| Placing the order | `place_order` is **not** a model tool; the `place` node calls it only after a typed "yes" (two above ₹2,000). The confirmation text is built from the server's preview, not by the model |
| Switching restaurants | The model may not set `replace_cart`. On a mismatch Genie asks the server's question ("Your cart has 2 dishes from X. Replace them with Y from Z?"); a typed yes replays the add with `replace_cart=true`, which the server accepts because it asked first |
| Runaway loops | At most 8 tool rounds per message. A repeated add of the same dish becomes "set quantity", and a repeated failing call stops the turn with the real reason, built from the cart |

**LLM layer** ([llm.py](backend/app/genie/llm.py)): LiteLLM, defaulting to
`gemini/gemini-3.5-flash-lite` with two fallback models. Each call has retries with backoff, a
hard 60-second timeout, and a skip for any model whose daily quota is exhausted. If every model
fails, Genie says so (`LLM_UNAVAILABLE`); the cart is untouched and nothing is ordered.

**Memory and telemetry:** chats are checkpointed in Postgres (`AsyncPostgresSaver`), so they
survive restarts. Each request writes an `agent_runs` row (model, tokens, cost, tool calls), and
each tool call writes a JSON log line.

**Voice** ([useVoice.ts](web/src/useVoice.ts)) lives entirely in the browser, through the Web
Speech API; the server receives ordinary text. Speech is less certain than typing, so **a spoken
message is never sent while a preview is waiting**, or after a failed turn: the words fill the
box and the user taps Send or Confirm. Starting the mic stops "Read aloud", so Genie does not
hear itself.

## 10. Trade-offs

| Choice | Why | What it costs |
|---|---|---|
| **One process** for API, MCP, agent, web, simulator and event hub | One deploy, one origin (no CORS), and Genie uses `/mcp` the same way outside clients do | Everything scales together. In-memory rate limits and live-tracking queues assume one replica |
| **Stateless MCP** (`stateless_http`, JSON responses) | Any request can hit any worker, and clients need no session handling; all state is in Postgres | No server-pushed MCP notifications; clients poll `track_order` (the web app streams over SSE instead) |
| **Opaque bearer tokens** (`twg_` + 256 random bits, stored as SHA-256) | One token works for REST and MCP; tokens are revocable and expire; a database leak exposes no usable tokens; test tokens can be issued instantly | No OAuth flow: Claude Desktop needs the `mcp-remote` bridge, and claude.ai custom connectors aren't supported |
| **One cart, one restaurant**, switching asks first and the old cart is kept | Every "yes" maps to one total, one kitchen and one ETA; nothing is emptied without the user agreeing, and the old cart is one tap away | Ordering from two restaurants means two orders |
| **The model tags each dish once**, in the background, for suggestions | Reads need no model call, so the cost grows with distinct dish names, not with users. Saving a dish never waits for the model, and a wrong tag cannot affect safety | A new dish is untagged for up to a minute, and nothing learns from real orders yet |
| **Rules in code, not prompts** | Deterministic, testable, and identical for every client | Each new rule needs code and tests, not a prompt edit |
| **Rule-based constraint parsing** | "No peanuts" can never be forgotten by a model | Unusual phrasings fall through to the model, though the server still enforces the profile |
| **Hinglish by phrase rules** | Allergies and consent stay deterministic, and "do" (two, or give) is never guessed as a yes | New phrasings need new rules; Hindi script is refused rather than guessed |
| **Voice in the browser** | No audio reaches our server, and no speech cost | Depends on the browser, which may use its own cloud speech service |
| **Simulated time** (`SIM_SPEED=60`) | A 40-minute delivery finishes in under a minute in demos and tests | Not real-time; the window to cancel is under a second |
| **Opening hours shown, not enforced by default** | Enforcing them would close 108 of 120 restaurants during late-night grading | `ENFORCE_OPEN_HOURS=true` turns it on |

## 11. What would change at real scale

- **Split the background work out.** Run the simulator, which would become a real
  order-state integration, as its own worker; it already uses `FOR UPDATE SKIP LOCKED`, so
  several can run at once. The live-tracking hub would move to Redis pub/sub or a managed
  broker, so the API can run many replicas.
- **Shared rate limits** in Redis instead of per-process counters, plus per-user quotas on
  Genie, which spends LLM money.
- **Real identity.** An OAuth 2.1 authorization server, so MCP clients connect without a bridge
  and users approve scopes, with short-lived access tokens instead of long-lived bearer tokens.
- **Group orders.** Push changes over SSE instead of polling, let guests join without an account,
  and split the bill once payments exist.
- **Payments and idempotency keys.** A payment step between preview and place, with
  provider-side idempotency keys on top of the single-use confirmation id.
- **Search** pushed down to an index. Today a search loads one city's catalogue (about 500
  dishes) and scores the text in the service. At real scale that becomes Postgres full-text
  search or OpenSearch, using the trigram index on dish names that already exists, with caching
  for menus.
- **Agent operations.** Evals in CI on every prompt or model change, tracing (OpenTelemetry)
  across graph nodes and tool calls, and a paid LLM tier with a second provider as fallback.
- **Data hygiene.** Run the injection scan on every catalogue update, not only at seed time,
  with flagged text queued for human review; and purge test (`is_eval`) users on a schedule.
