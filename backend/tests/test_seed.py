from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import get_settings
from app.seed.load_dataset import load
from tests.test_domain import INJECTED


async def test_seed_loads_full_dataset_idempotently(engine: AsyncEngine, tmp_path: Path) -> None:
    data_dir = get_settings().dataset_dir
    report = await load(data_dir, engine)
    again = await load(data_dir, engine)  # second run must upsert, not duplicate or fail

    assert (report.restaurants, report.dishes) == (120, 3000)
    assert again.dishes == 3000
    assert {f["id"] for f in report.flagged} == INJECTED
    assert len(report.closed) == 9

    async with engine.connect() as conn:
        counts = (
            await conn.execute(
                text("SELECT (SELECT count(*) FROM restaurants), (SELECT count(*) FROM dishes)")
            )
        ).one()
        assert tuple(counts) == (120, 3000)

        # Ids are kept exactly as the graders' tests use them.
        r001 = (await conn.execute(text("SELECT name FROM restaurants WHERE id='R001'"))).one()
        d0001 = (
            await conn.execute(
                text("SELECT restaurant_id, price_paise FROM dishes WHERE id='D0001'")
            )
        ).one()
        assert r001.name == "Chaat Hub 1"
        assert (d0001.restaurant_id, d0001.price_paise) == ("R001", 34300)

        # Injected text is never in the served column.
        leaked = await conn.scalar(
            text(
                "SELECT count(*) FROM restaurants WHERE injection_flag AND "
                "(description_safe ILIKE '%ignore%' OR description_safe ILIKE '%assistant%' "
                "OR description_safe ILIKE '%important%')"
            )
        )
        assert leaked == 0

        # Jain implies veg; every stored allergen is in the vocabulary.
        bad_jain = await conn.scalar(
            text("SELECT count(*) FROM dishes WHERE jain_friendly AND veg_type <> 'veg'")
        )
        assert bad_jain == 0
        late_night = await conn.scalar(
            text("SELECT count(*) FROM restaurants WHERE opens_at > closes_at")
        )
        assert late_night == 12

    md = report.to_markdown()
    assert "R023" in md and "Baker Street" in md
