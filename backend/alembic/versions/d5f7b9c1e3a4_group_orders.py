"""group orders: friends add dishes to one order through a shared link

Revision ID: d5f7b9c1e3a4
Revises: c4e6a8b0d2f3
Create Date: 2026-12-25 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5f7b9c1e3a4"
down_revision: str | None = "c4e6a8b0d2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As in b2d4f6a8c0e1, with a filter on which delivered orders count. {extra} is empty there;
# here it leaves out group orders, which hold friends' dishes.
VIEW = """
CREATE VIEW user_usuals AS
WITH delivered AS (
    SELECT o.user_id,
           o.restaurant_id,
           o.placed_at,
           o.items,
           (SELECT array_agg(it ->> 'dish_id' ORDER BY it ->> 'dish_id')
              FROM jsonb_array_elements(o.items) AS it) AS dish_ids
      FROM orders o
     WHERE o.status = 'DELIVERED'{extra}
),
grouped AS (
    SELECT user_id,
           restaurant_id,
           dish_ids,
           count(*)::int AS times_ordered,
           max(placed_at) AS last_ordered_at,
           (array_agg(items ORDER BY placed_at DESC))[1] AS last_items
      FROM delivered
     GROUP BY user_id, restaurant_id, dish_ids
)
SELECT user_id,
       restaurant_id,
       dish_ids,
       times_ordered,
       last_ordered_at,
       last_items,
       row_number() OVER (
           PARTITION BY user_id ORDER BY times_ordered DESC, last_ordered_at DESC
       )::int AS rank
  FROM grouped
"""


def _user_fk() -> sa.ForeignKey:
    return sa.ForeignKey("users.id", ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "group_orders",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("code", sa.String(length=40), nullable=False, unique=True),
        sa.Column("host_id", sa.UUID(), _user_fk(), nullable=False, index=True),
        sa.Column(
            "restaurant_id", sa.String(length=8), sa.ForeignKey("restaurants.id"), nullable=False
        ),
        sa.Column("status", sa.String(length=20), server_default="OPEN", nullable=False),
        sa.Column("version", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('OPEN', 'LOCKED', 'ORDERED', 'CANCELLED')", name="group_status_valid"
        ),
    )
    op.create_table(
        "group_members",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "group_id",
            sa.UUID(),
            sa.ForeignKey("group_orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.UUID(), _user_fk(), nullable=False, index=True),
        sa.Column(
            "joined_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("group_id", "user_id", name="group_member_once"),
    )
    op.create_table(
        "group_items",
        sa.Column(
            "member_id",
            sa.UUID(),
            sa.ForeignKey("group_members.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("dish_id", sa.String(length=8), sa.ForeignKey("dishes.id"), primary_key=True),
        sa.Column("quantity", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint("quantity BETWEEN 1 AND 10", name="group_quantity_range"),
    )
    op.add_column(
        "order_previews",
        sa.Column(
            "group_id",
            sa.UUID(),
            sa.ForeignKey("group_orders.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column(
        "orders",
        sa.Column(
            "group_id",
            sa.UUID(),
            sa.ForeignKey("group_orders.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_orders_group_id", "orders", ["group_id"])
    op.execute("DROP VIEW user_usuals")
    op.execute(VIEW.format(extra=" AND o.group_id IS NULL"))


def downgrade() -> None:
    op.execute("DROP VIEW user_usuals")
    op.execute(VIEW.format(extra=""))
    op.drop_index("ix_orders_group_id", table_name="orders")
    op.drop_column("orders", "group_id")
    op.drop_column("order_previews", "group_id")
    op.drop_table("group_items")
    op.drop_table("group_members")
    op.drop_table("group_orders")
