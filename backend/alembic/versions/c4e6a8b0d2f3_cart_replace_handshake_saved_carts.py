"""carts: replace-cart challenge; saved_carts: the last replaced cart

Revision ID: c4e6a8b0d2f3
Revises: b2d4f6a8c0e1
Create Date: 2026-12-24 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c4e6a8b0d2f3"
down_revision: str | None = "b2d4f6a8c0e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "carts",
        sa.Column(
            "replace_challenge_restaurant_id",
            sa.String(length=8),
            sa.ForeignKey("restaurants.id"),
            nullable=True,
        ),
    )
    op.add_column("carts", sa.Column("replace_challenge_version", sa.Integer(), nullable=True))
    op.add_column(
        "carts", sa.Column("replace_challenged_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_table(
        "saved_carts",
        sa.Column(
            "user_id",
            sa.UUID(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "restaurant_id", sa.String(length=8), sa.ForeignKey("restaurants.id"), nullable=False
        ),
        sa.Column("items", postgresql.JSONB(), nullable=False),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("saved_carts")
    op.drop_column("carts", "replace_challenged_at")
    op.drop_column("carts", "replace_challenge_version")
    op.drop_column("carts", "replace_challenge_restaurant_id")
