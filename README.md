# Twiggy Genie

A food-ordering commerce API with an MCP server and the Genie ordering agent. One FastAPI service on
Postgres. The build plan is in the project's Claude Doc; this README grows with each phase.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Skeleton, schema, dataset seed, injection scan | Done |
| 2 | Auth, profile, `/api/eval/token` | Next |
| 3–10 | Commerce, guardrails, MCP, Genie, web, evals, deploy, extras | Planned |

## Run locally

Needs Docker. Host ports are 55432 (Postgres) and 8010 (API); change them in `.env`.

```sh
cp .env.example .env
docker compose up --build        # migrates, seeds the dataset, starts the API
curl localhost:8010/healthz      # {"status":"ok","restaurants":120,"dishes":3000}
```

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
