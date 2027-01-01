from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.identity import normalize_email, normalize_phone
from app.inventory_service import CRITICAL_STOCK_THRESHOLD

IntentType = Literal[
    "order",
    "stock_query",
    "list_products",
    "add_client",
    "order_history",
    "blocked",
    "greeting",
    "auth",
    "unknown",
]
ParserSource = Literal["openrouter", "fallback"]
SlotName = Literal["product", "quantity", "client", "phone", "email"]
Role = Literal["customer", "operator", "manager"]


class NaturalLanguagePrompt(BaseModel):
    prompt: str
    locale: str | None = Field(
        default=None,
        description="Response locale ('ro' or 'en'); auto-detected when omitted",
    )
    conversation_id: str | None = Field(
        default=None,
        max_length=64,
        description="Conversation identifier returned by a previous response, used to continue a clarification",
    )


class ClientResolutionRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    phone: str | None = Field(default=None, min_length=1, max_length=32)
    email: str | None = Field(default=None, min_length=1, max_length=254)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name must not be blank")
        return cleaned

    @field_validator("phone")
    @classmethod
    def canonicalize_phone(cls, value: str | None) -> str | None:
        return normalize_phone(value)

    @field_validator("email")
    @classmethod
    def canonicalize_email(cls, value: str | None) -> str | None:
        return normalize_email(value)

    @model_validator(mode="after")
    def require_identifier(self) -> Self:
        if self.name is None and self.phone is None and self.email is None:
            raise ValueError("Provide a client name, phone number or email")
        return self


class ClientRecord(BaseModel):
    """A stored client as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str | None
    email: str | None
    phone: str | None


class ClientResolutionResponse(ClientRecord):
    created: bool


class ProductCreate(BaseModel):
    """A new product with its initial stock (US-08)."""

    name: str = Field(min_length=1, max_length=200)
    price: float = Field(ge=0, le=1_000_000, description="Unit price in RON")
    stock_quantity: int = Field(ge=0, description="Initial quantity in stock")
    category: str = Field(
        min_length=1,
        max_length=60,
        description="Product category; products in the same category are offered as alternatives (US-13)",
    )

    @field_validator("name", "category")
    @classmethod
    def strip_name(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Value must not be blank")
        return cleaned

    @field_validator("price")
    @classmethod
    def round_price(cls, value: float) -> float:
        return round(value, 2)


class ProductRecord(BaseModel):
    """A stored product as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    category: str
    price: float
    stock_quantity: int
    critical_threshold: int = Field(
        default=CRITICAL_STOCK_THRESHOLD,
        description="Stock level at or below which the product is considered critical (US-10)",
    )


class ExtractedEntities(BaseModel):
    product: str | None = Field(default=None, description="Detected product name")
    quantity: int | None = Field(default=None, description="Detected product quantity")
    client: str | None = Field(default=None, description="Detected client full name")
    phone: str | None = Field(
        default=None, description="Detected phone number in canonical international form"
    )
    email: str | None = Field(default=None, description="Detected email address (lowercase)")


class ParsedMessage(BaseModel):
    intent: IntentType
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    entities: ExtractedEntities = Field(default_factory=ExtractedEntities)
    source: ParserSource = Field(default="fallback")


class OrderRecord(BaseModel):
    """A stored order as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: int
    client_name: str | None = None
    product_id: int | None
    product_name: str
    quantity: int
    unit_price: float
    total_price: float
    status: str
    created_at: datetime | None = None


# Harmful-message categories of the safety filter (US-21).
SafetyCategory = Literal["threats", "harassment", "sexual", "self_harm", "illegal", "spam"]


class CommandResponse(BaseModel):
    received_prompt: str
    intent: IntentType
    confidence: float
    entities: ExtractedEntities
    source: ParserSource
    reply: str
    conversation_id: str | None = Field(
        default=None, description="Conversation identifier to send back on the next turn"
    )
    needs_clarification: bool = Field(
        default=False, description="True when the chatbot is waiting for missing details"
    )
    missing_fields: list[SlotName] = Field(
        default_factory=list, description="Slots the chatbot is asking the user to provide"
    )
    order_ready: bool = Field(
        default=False, description="True when an order request is complete and ready to be placed"
    )
    client_record: ClientResolutionResponse | None = Field(
        default=None, description="The stored client, set when an add-client request completes"
    )
    order_record: OrderRecord | None = Field(
        default=None, description="The stored order, set when an order is placed"
    )
    role: Role = Field(default="customer", description="Active role for this response")
    safety_category: SafetyCategory | None = Field(
        default=None,
        description="Why the safety filter blocked the message (intent 'blocked'); null while paused",
    )
    auth_token: str | None = Field(
        default=None,
        description="Signed bearer token when role changes; empty string clears stored token",
    )
