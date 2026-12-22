"""order_previews: high-value and over-budget challenge timestamps

Revision ID: a1c3e5f7b9d2
Revises: fe11592ba326
Create Date: 2026-12-22 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1c3e5f7b9d2"
down_revision: str | None = "fe11592ba326"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "order_previews",
        sa.Column("high_value_challenged_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "order_previews",
        sa.Column("over_budget_challenged_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("order_previews", "over_budget_challenged_at")
    op.drop_column("order_previews", "high_value_challenged_at")
