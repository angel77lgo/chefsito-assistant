from ninja import Schema
from pydantic import Field


class PantryTextIn(Schema):
    text: str = Field(..., min_length=1, max_length=4000)


class PantryItemOut(Schema):
    id: str
    name: str
    category: str
    quantity: float
    unit: str
    expires_at: str


class StructuredPantryItemOut(Schema):
    id: str
    name: str
    normalized_name: str
    category: str
    quantity: float
    unit: str
    expires_at: str
    low_stock_threshold: float
    is_low_stock: bool
    is_expired: bool
    updated_at: str


class PantryCategoryGroupOut(Schema):
    category: str
    label: str
    count: int
    items: list[StructuredPantryItemOut]


class StructuredPantryOut(Schema):
    user_id: str
    total_items: int
    low_stock_count: int
    expired_count: int
    categories: list[PantryCategoryGroupOut]
