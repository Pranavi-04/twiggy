"""user_usuals view: a user's repeat orders (restaurant + dish set), ranked

Revision ID: b2d4f6a8c0e1
Revises: a1c3e5f7b9d2
Create Date: 2026-12-22 11:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b2d4f6a8c0e1"
down_revision: str | None = "a1c3e5f7b9d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# One row per (user, restaurant, set of dishes) over DELIVERED orders only. Quantities come from
# the most recent of those orders. rank 1 is the most ordered, ties broken by the most recent.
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
     WHERE o.status = 'DELIVERED'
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


def upgrade() -> None:
    op.execute(VIEW)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS user_usuals")
