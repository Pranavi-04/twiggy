"""dish tags: which meals and weather each dish suits, filled in by the model once per dish

Revision ID: e6a8c0d2f4b5
Revises: d5f7b9c1e3a4
Create Date: 2026-12-28 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "e6a8c0d2f4b5"
down_revision: str | None = "d5f7b9c1e3a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for name in ("meal_slots", "weather_tags"):
        op.add_column(
            "dishes", sa.Column(name, ARRAY(sa.Text()), nullable=False, server_default="{}")
        )
    op.add_column("dishes", sa.Column("tagged_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "meal_slots_valid",
        "dishes",
        "meal_slots <@ ARRAY['breakfast', 'lunch', 'snack', 'dinner', 'late_night']",
    )
    op.create_check_constraint(
        "weather_tags_valid", "dishes", "weather_tags <@ ARRAY['rain', 'hot', 'cold']"
    )


def downgrade() -> None:
    op.drop_constraint("weather_tags_valid", "dishes")
    op.drop_constraint("meal_slots_valid", "dishes")
    for name in ("tagged_at", "weather_tags", "meal_slots"):
        op.drop_column("dishes", name)
