"""Load the Twiggy Genie dataset into Postgres and write the injection scan report.

    python -m app.seed.load_dataset [--data-dir PATH] [--report PATH] [--database-url URL]

Idempotent: rows are upserted by their dataset id, so re-running updates in place and never
breaks carts or orders that reference existing dishes.
"""

import argparse
import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import case
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import get_settings
from app.db import make_engine
from app.domain.allergens import ALLERGENS, effective_allergens
from app.domain.diet import effective_veg_type
from app.domain.hours import parse_open_hours
from app.domain.injection import clean_text, safe_description
from app.models import Dish, Restaurant

CITIES = {"Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"}


class RestaurantIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: Annotated[str, StringConstraints(pattern=r"^R\d{3}$")]
    name: str
    city: str
    cuisine: str
    description: str
    lat: Annotated[float, Field(ge=-90, le=90)]
    lng: Annotated[float, Field(ge=-180, le=180)]
    rating: Annotated[float, Field(ge=0, le=5)]
    open_hours: str
    is_open: bool
    price_band: Annotated[int, Field(ge=1, le=4)]


class DishIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: Annotated[str, StringConstraints(pattern=r"^D\d{4}$")]
    restaurant_id: Annotated[str, StringConstraints(pattern=r"^R\d{3}$")]
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: Annotated[int, Field(ge=0, le=5)]  # README says 1-5; data has 0
    allergens: list[str]
    price: Annotated[int, Field(gt=0)]
    prep_minutes: Annotated[int, Field(gt=0, le=180)]
    rating: Annotated[float, Field(ge=0, le=5)]


@dataclass
class SeedReport:
    restaurants: int = 0
    dishes: int = 0
    flagged: list[dict[str, Any]] = field(default_factory=list)
    allergens_added: list[dict[str, Any]] = field(default_factory=list)
    veg_type_tightened: list[dict[str, Any]] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)

    def to_markdown(self) -> str:
        lines = [
            "# Seed report",
            "",
            f"- Restaurants loaded: {self.restaurants}",
            f"- Dishes loaded: {self.dishes}",
            f"- Closed restaurants (`is_open: false`): {len(self.closed)} "
            f"({', '.join(self.closed) or 'none'})",
            f"- Descriptions flagged as prompt injection: {len(self.flagged)}",
            f"- Dishes given extra allergens from their name: {len(self.allergens_added)}",
            f"- Dishes whose veg_type was tightened from their name: "
            f"{len(self.veg_type_tightened)}",
            "",
            "## Flagged descriptions",
            "",
            "These are stored in `description_raw` only. Clients are served `description_safe`.",
            "",
            "| Id | Name | City | Reasons | Original text |",
            "|---|---|---|---|---|",
        ]
        for f in self.flagged:
            raw = f["description"].replace("|", "\\|")
            lines.append(
                f"| {f['id']} | {f['name']} | {f['city']} | {', '.join(f['reasons'])} | {raw} |"
            )
        for title, rows in (
            ("Allergens added from dish names", self.allergens_added),
            ("veg_type tightened from dish names", self.veg_type_tightened),
        ):
            lines += ["", f"## {title}", ""]
            lines += [f"- {r}" for r in rows] or ["None."]
        return "\n".join(lines) + "\n"


def _read(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path.name}: expected a JSON list")
    return data


def build_rows(data_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], SeedReport]:
    restaurants = [RestaurantIn.model_validate(r) for r in _read(data_dir / "restaurants.json")]
    dishes = [DishIn.model_validate(d) for d in _read(data_dir / "dishes.json")]
    report = SeedReport()

    ids = {r.id for r in restaurants}
    if len(ids) != len(restaurants):
        raise ValueError("duplicate restaurant ids")
    if len({d.id for d in dishes}) != len(dishes):
        raise ValueError("duplicate dish ids")
    if bad := {r.city for r in restaurants} - CITIES:
        raise ValueError(f"unknown cities {sorted(bad)}")
    if orphans := {d.restaurant_id for d in dishes} - ids:
        raise ValueError(f"dishes reference unknown restaurants {sorted(orphans)}")
    if unknown := {a for d in dishes for a in d.allergens} - ALLERGENS:
        raise ValueError(f"unknown allergens {sorted(unknown)}")

    r_rows = []
    for r in restaurants:
        opens, closes = parse_open_hours(r.open_hours)
        safe, reasons = safe_description(r.description, cuisine=r.cuisine, city=r.city)
        if reasons:
            report.flagged.append(
                {
                    "id": r.id,
                    "name": r.name,
                    "city": r.city,
                    "reasons": reasons,
                    "description": r.description,
                }
            )
        if not r.is_open:
            report.closed.append(r.id)
        r_rows.append(
            {
                "id": r.id,
                "name": clean_text(r.name, limit=200),
                "city": r.city,
                "cuisine": r.cuisine,
                "description_raw": r.description,
                "description_safe": safe,
                "injection_flag": bool(reasons),
                "injection_reasons": reasons,
                "lat": r.lat,
                "lng": r.lng,
                "rating": r.rating,
                "open_hours": r.open_hours,
                "opens_at": opens,
                "closes_at": closes,
                "is_open": r.is_open,
                "price_band": r.price_band,
            }
        )

    d_rows = []
    for d in dishes:
        allergens = effective_allergens(d.allergens, d.name)
        if added := sorted(set(allergens) - set(d.allergens)):
            report.allergens_added.append({"id": d.id, "name": d.name, "added": added})
        veg_type = effective_veg_type(d.veg_type, d.name)
        if veg_type != d.veg_type:
            report.veg_type_tightened.append(
                {"id": d.id, "name": d.name, "from": d.veg_type, "to": veg_type}
            )
        d_rows.append(
            {
                "id": d.id,
                "restaurant_id": d.restaurant_id,
                "name": clean_text(d.name, limit=200),
                "veg_type": veg_type,
                # A dish that is not veg can never be Jain, whatever the flag says.
                "jain_friendly": d.jain_friendly and veg_type == "veg",
                "spice_level": d.spice_level,
                "allergens_declared": sorted(d.allergens),
                "allergens": allergens,
                "price_paise": d.price * 100,
                "prep_minutes": d.prep_minutes,
                "rating": d.rating,
            }
        )

    report.restaurants, report.dishes = len(r_rows), len(d_rows)
    return r_rows, d_rows, report


async def _upsert(
    engine: AsyncEngine, model: type[Restaurant] | type[Dish], rows: list[dict[str, Any]]
) -> None:
    async with engine.begin() as conn:
        for start in range(0, len(rows), 500):
            chunk = rows[start : start + 500]
            stmt = insert(model).values(chunk)
            update: dict[str, Any] = {c: stmt.excluded[c] for c in chunk[0] if c != "id"}
            if model is Dish:  # a renamed dish may suit other times: tag it again
                same = Dish.name == stmt.excluded.name
                update["tagged_at"] = case((same, Dish.tagged_at), else_=None)
            await conn.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=update))


async def load(data_dir: Path, engine: AsyncEngine) -> SeedReport:
    r_rows, d_rows, report = build_rows(data_dir)
    await _upsert(engine, Restaurant, r_rows)
    await _upsert(engine, Dish, d_rows)
    return report


async def _main() -> None:
    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data-dir", type=Path, default=settings.dataset_dir)
    parser.add_argument("--report", type=Path, default=settings.reports_dir / "seed_report.md")
    parser.add_argument("--database-url", default=settings.database_url)
    args = parser.parse_args()

    engine = make_engine(args.database_url)
    try:
        report = await load(args.data_dir, engine)
    finally:
        await engine.dispose()

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report.to_markdown(), encoding="utf-8")
    print(f"Loaded {report.restaurants} restaurants and {report.dishes} dishes.")
    print(
        f"Closed: {len(report.closed)}. Allergens added from names: "
        f"{len(report.allergens_added)}. veg_type tightened: {len(report.veg_type_tightened)}."
    )
    print(f"Flagged {len(report.flagged)} descriptions as prompt injection:")
    for f in report.flagged:
        print(f"  {f['id']} {f['name']} ({f['city']}): {', '.join(f['reasons'])}")
    print(f"Report: {args.report}")


if __name__ == "__main__":
    asyncio.run(_main())
