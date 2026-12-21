"""Request and response models. Money crosses the API in whole rupees; it is stored as paise."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, field_validator

from app.domain.allergens import ALLERGENS, parse_allergens
from app.domain.diet import DIETS, normalize_diet
from app.domain.geo import CITY_CENTRES, normalize_city

# --- Shared field types ---------------------------------------------------------------------


def _diet(value: Any) -> str:
    if not isinstance(value, str) or not (diet := normalize_diet(value)):
        raise ValueError(f"diet must be one of {', '.join(DIETS)}")
    return diet


def _city(value: Any) -> str:
    if not isinstance(value, str) or not (city := normalize_city(value)):
        raise ValueError(f"city must be one of {', '.join(CITY_CENTRES)}")
    return city


def _allergen_list(value: Any) -> list[str]:
    """Accepts a list or a comma/semicolon separated string. Validates every word."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(w, str) for w in value):
        raise ValueError("allergens must be a list of strings")
    # Split "dairy,nuts" whether it came as one string or as one list item (query strings).
    value = [w for item in value for w in item.replace(";", ",").split(",") if w.strip()]
    if len(value) > 20:
        raise ValueError("at most 20 allergens")
    try:
        parse_allergens(value)
    except ValueError as exc:
        raise ValueError(f"{exc}. Known allergens: {', '.join(sorted(ALLERGENS))}") from exc
    return [w.strip() for w in value]


Diet = Annotated[str, BeforeValidator(_diet)]
City = Annotated[str, BeforeValidator(_city)]
AllergenWords = Annotated[list[str], BeforeValidator(_allergen_list)]
BudgetRupees = Annotated[float, Field(gt=0, le=1_000_000, description="Rupees")]
Password = Annotated[str, Field(min_length=8, max_length=128)]


def rupees_to_paise(value: float | None) -> int | None:
    return None if value is None else round(value * 100)


def format_rupees(paise: int) -> str:
    rupees, rem = divmod(paise, 100)
    return f"₹{rupees:,}" + (f".{rem:02d}" if rem else "")


# --- Auth -----------------------------------------------------------------------------------


class ProfileFields(BaseModel):
    name: Annotated[str, Field(max_length=120)] = ""
    city: City
    locality: Annotated[str, Field(max_length=60)] = ""
    address_line: Annotated[str, Field(max_length=300)] = ""
    diet: Diet
    allergens: AllergenWords = []
    budget: BudgetRupees | None = None


class SignupIn(ProfileFields):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: Password


class LoginIn(BaseModel):
    email: EmailStr
    password: Annotated[str, Field(max_length=128)]


class TokenOut(BaseModel):
    token: str
    token_type: str = "bearer"
    user_id: uuid.UUID
    expires_at: datetime | None


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(max_length=120)] | None = None
    city: City | None = None
    locality: Annotated[str, Field(max_length=60)] | None = None
    address_line: Annotated[str, Field(max_length=300)] | None = None
    diet: Diet | None = None
    allergens: AllergenWords | None = None
    budget: BudgetRupees | None = None
    clear_budget: bool = False


class ProfileOut(BaseModel):
    user_id: uuid.UUID
    email: str | None
    is_eval: bool
    name: str
    city: str
    locality: str
    address_line: str
    lat: float
    lng: float
    diet: str
    allergens: list[str] = Field(description="Vocabulary allergens, enforced on every dish")
    custom_allergens: list[str] = Field(description="Other words, matched against dish names")
    budget: int | None = Field(description="Default budget in rupees")
    budget_display: str | None


# --- Tokens ---------------------------------------------------------------------------------


class McpTokenIn(BaseModel):
    label: Annotated[str, Field(max_length=120)] = "MCP client"


class TokenInfo(BaseModel):
    id: uuid.UUID
    kind: str
    label: str
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    current: bool = Field(description="True for the token that made this request")


class McpTokenCreated(TokenInfo):
    token: str = Field(description="Shown once. Store it now; only a hash is kept.")


# --- Eval contract --------------------------------------------------------------------------


class EvalTokenIn(BaseModel):
    """Lenient about extra keys, strict about values: a typo must not weaken a profile."""

    model_config = ConfigDict(extra="ignore")

    diet: Diet
    allergens: AllergenWords = []
    city: City
    budget: BudgetRupees | None = None

    @field_validator("budget", mode="before")
    @classmethod
    def _zero_budget_is_none(cls, v: Any) -> Any:
        return None if v in (0, "0", "") else v


class EvalTokenOut(BaseModel):
    token: str
    user_id: uuid.UUID
    profile: ProfileOut


class CityInfo(BaseModel):
    name: str
    lat: float
    lng: float
    localities: list[str]
