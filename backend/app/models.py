"""Database schema. Money is always integer paise. Every user-owned row has a non-null user_id."""

import uuid
from datetime import datetime, time
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.domain.diet import DIETS

VEG_TYPES = ("veg", "egg", "nonveg")
ORDER_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED")
GROUP_STATUSES = ("OPEN", "LOCKED", "ORDERED", "CANCELLED")
TOKEN_KINDS = ("web", "mcp", "eval")


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    pass


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# --- Users and auth -------------------------------------------------------------------------


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Eval users are created without an email or password.
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str | None] = mapped_column(Text)
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = _now()


class Profile(Base):
    __tablename__ = "profiles"
    __table_args__ = (CheckConstraint(_in("diet", DIETS), name="diet_valid"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(120), default="", server_default="")
    city: Mapped[str] = mapped_column(String(60))
    address_line: Mapped[str] = mapped_column(Text, default="", server_default="")
    locality: Mapped[str] = mapped_column(String(60), default="", server_default="")
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    diet: Mapped[str] = mapped_column(String(10))
    # Vocabulary allergens (dairy, peanut, ...). Matched against dish allergen lists.
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    # Words outside the vocabulary ("fish"). Matched against dish names, never ignored.
    custom_allergens: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    budget_paise: Mapped[int | None] = mapped_column(Integer)


class AuthToken(Base):
    __tablename__ = "auth_tokens"
    __table_args__ = (CheckConstraint(_in("kind", TOKEN_KINDS), name="kind_valid"),)

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 hex
    # Public handle for listing and revoking; the hash itself is never sent to clients.
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(10))
    label: Mapped[str] = mapped_column(String(120), default="", server_default="")
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- Catalogue ------------------------------------------------------------------------------


class Restaurant(Base):
    __tablename__ = "restaurants"
    __table_args__ = (Index("ix_restaurants_city_open", "city", "is_open"),)

    id: Mapped[str] = mapped_column(String(8), primary_key=True)  # R001 (kept from dataset)
    name: Mapped[str] = mapped_column(String(200))
    city: Mapped[str] = mapped_column(String(60))
    cuisine: Mapped[str] = mapped_column(String(60))
    # Never sent to an LLM. Tools only ever return description_safe.
    description_raw: Mapped[str] = mapped_column(Text)
    description_safe: Mapped[str] = mapped_column(Text)
    injection_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    injection_reasons: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default="{}"
    )
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    rating: Mapped[float] = mapped_column(Numeric(2, 1, asdecimal=False))
    open_hours: Mapped[str] = mapped_column(String(20))  # "10:00-23:00", may cross midnight
    opens_at: Mapped[time] = mapped_column(Time)
    closes_at: Mapped[time] = mapped_column(Time)
    is_open: Mapped[bool] = mapped_column(Boolean)
    price_band: Mapped[int] = mapped_column(SmallInteger)


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint(_in("veg_type", VEG_TYPES), name="veg_type_valid"),
        CheckConstraint("spice_level BETWEEN 0 AND 5", name="spice_range"),
        CheckConstraint("price_paise > 0", name="price_positive"),
        CheckConstraint(
            "meal_slots <@ ARRAY['breakfast', 'lunch', 'snack', 'dinner', 'late_night']",
            name="meal_slots_valid",
        ),
        CheckConstraint("weather_tags <@ ARRAY['rain', 'hot', 'cold']", name="weather_tags_valid"),
        Index("ix_dishes_allergens", "allergens", postgresql_using="gin"),
        Index(
            "ix_dishes_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(String(8), primary_key=True)  # D0001 (kept from dataset)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    # Effective veg_type: the dataset value, made stricter if the name says otherwise.
    veg_type: Mapped[str] = mapped_column(String(10))
    jain_friendly: Mapped[bool] = mapped_column(Boolean)
    spice_level: Mapped[int] = mapped_column(SmallInteger)
    # allergens = allergens_declared ∪ allergens inferred from the dish name.
    allergens_declared: Mapped[list[str]] = mapped_column(ARRAY(Text))
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text))
    price_paise: Mapped[int] = mapped_column(Integer)
    prep_minutes: Mapped[int] = mapped_column(SmallInteger)
    rating: Mapped[float] = mapped_column(Numeric(2, 1, asdecimal=False))
    is_available: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # When people like to eat it (services/dish_tags.py). Only orders the suggestions. An empty
    # tagged_at means the model has not looked at it yet.
    meal_slots: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    weather_tags: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    tagged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- Cart, preview, orders ------------------------------------------------------------------


class Cart(Base):
    __tablename__ = "carts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    restaurant_id: Mapped[str | None] = mapped_column(ForeignKey("restaurants.id"))
    version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # The ask-before-switching handshake. When add_to_cart first refuses a dish from another
    # restaurant (CART_RESTAURANT_MISMATCH), it records that restaurant and this cart version;
    # replace_cart=true is accepted only for the same restaurant on the same, unchanged cart.
    replace_challenge_restaurant_id: Mapped[str | None] = mapped_column(
        ForeignKey("restaurants.id")
    )
    replace_challenge_version: Mapped[int | None] = mapped_column(Integer)
    replace_challenged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SavedCart(Base):
    """The user's last replaced cart, kept so one tap can restore it. One per user."""

    __tablename__ = "saved_carts"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)  # [{dish_id, quantity}]
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (CheckConstraint("quantity BETWEEN 1 AND 10", name="quantity_range"),)

    cart_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("carts.id", ondelete="CASCADE"), primary_key=True
    )
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    quantity: Mapped[int] = mapped_column(SmallInteger)
    unit_price_paise: Mapped[int] = mapped_column(Integer)


class GroupOrder(Base):
    """Friends adding dishes from one restaurant to one order, placed by the host."""

    __tablename__ = "group_orders"
    __table_args__ = (CheckConstraint(_in("status", GROUP_STATUSES), name="group_status_valid"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(40), unique=True)  # 128 random bits, in the link
    host_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    status: Mapped[str] = mapped_column(String(20), default="OPEN", server_default="OPEN")
    # Bumped by every change, like Cart.version: ties a confirmation id to what the host saw.
    version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GroupMember(Base):
    __tablename__ = "group_members"
    __table_args__ = (UniqueConstraint("group_id", "user_id", name="group_member_once"),)

    # What other members see instead of the user id.
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    group_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("group_orders.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    joined_at: Mapped[datetime] = _now()
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # by the host


class GroupItem(Base):
    __tablename__ = "group_items"
    __table_args__ = (CheckConstraint("quantity BETWEEN 1 AND 10", name="group_quantity_range"),)

    member_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("group_members.id", ondelete="CASCADE"), primary_key=True
    )
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    quantity: Mapped[int] = mapped_column(SmallInteger)


class OrderPreview(Base):
    """The confirmation id. Single use, short expiry, tied to one cart version."""

    __tablename__ = "order_previews"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # cnf_<128-bit random>
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    cart_version: Mapped[int] = mapped_column(Integer)
    # Set for a group order; cart_version is then the group's version.
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("group_orders.id", ondelete="CASCADE")
    )
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    subtotal_paise: Mapped[int] = mapped_column(Integer)
    delivery_fee_paise: Mapped[int] = mapped_column(Integer)
    total_paise: Mapped[int] = mapped_column(Integer)
    eta_min: Mapped[int] = mapped_column(Integer)
    high_value: Mapped[bool] = mapped_column(Boolean)
    over_budget: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When place_order first refused this preview for lack of the user's second yes (high
    # value) or agreement (over budget). An ack is accepted only after that refusal reached
    # the client, so a model cannot pre-set the ack on its first call.
    high_value_challenged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    over_budget_challenged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(_in("status", ORDER_STATUSES), name="status_valid"),
        Index("ix_orders_user_placed", "user_id", "placed_at"),
        Index("ix_orders_status_next", "status", "next_step_at"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # ord_<random>
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    # Unique: a retried place_order with the same confirmation id cannot make a second order.
    preview_id: Mapped[str] = mapped_column(ForeignKey("order_previews.id"), unique=True)
    # A group order holds friends' dishes, so it never counts as the host's usual.
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("group_orders.id", ondelete="SET NULL"), index=True
    )
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    subtotal_paise: Mapped[int] = mapped_column(Integer)
    delivery_fee_paise: Mapped[int] = mapped_column(Integer)
    total_paise: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    prep_minutes: Mapped[int] = mapped_column(Integer)
    travel_minutes: Mapped[int] = mapped_column(Integer)
    eta_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    placed_at: Mapped[datetime] = _now()
    cancelled_reason: Mapped[str | None] = mapped_column(Text)


class OrderEvent(Base):
    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20))
    at: Mapped[datetime] = _now()


# --- Agent telemetry ------------------------------------------------------------------------


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    thread_id: Mapped[str] = mapped_column(String(80))
    model: Mapped[str] = mapped_column(String(120))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Numeric(10, 6, asdecimal=False), default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    outcome: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = _now()


__all__ = [
    "AgentRun",
    "AuthToken",
    "Base",
    "Cart",
    "CartItem",
    "Dish",
    "GroupItem",
    "GroupMember",
    "GroupOrder",
    "Order",
    "OrderEvent",
    "OrderPreview",
    "Profile",
    "Restaurant",
    "User",
]
