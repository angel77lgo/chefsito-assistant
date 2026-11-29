from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from django.db import transaction
from django.utils import timezone
from apps.agent_core.llm_port import get_llm_port
from apps.pantry.models import PantryCategory, PantryItem, User


class InvalidPantryCategoryError(ValueError):
    """Raised when an unknown pantry category filter is provided."""


def _serialize_pantry_item(item: PantryItem, *, now: datetime) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "name": item.name,
        "normalized_name": item.normalized_name,
        "category": item.category,
        "quantity": float(item.quantity),
        "unit": item.unit,
        "expires_at": item.expires_at.isoformat(),
        "low_stock_threshold": float(item.low_stock_threshold),
        "is_low_stock": item.quantity <= item.low_stock_threshold,
        "is_expired": item.expires_at < now,
        "updated_at": item.updated_at.isoformat(),
    }


def _query_user_pantry_items(
    *,
    user: User,
    include_empty: bool = False,
    category: str | None = None,
) -> list[PantryItem]:
    if category is not None and category not in PantryCategory.values:
        raise InvalidPantryCategoryError(f"Invalid pantry category: '{category}'.")

    queryset = PantryItem.objects.filter(user=user)
    if not include_empty:
        queryset = queryset.filter(quantity__gt=Decimal("0.00"))
    if category is not None:
        queryset = queryset.filter(category=category)

    return list(queryset.order_by("expires_at", "name", "id"))


def list_user_pantry_items(
    *,
    user: User,
    include_empty: bool = False,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """
    Returns the user's pantry items as a flat list ordered by expiration date and name.
    """
    items = _query_user_pantry_items(
        user=user,
        include_empty=include_empty,
        category=category,
    )
    now = timezone.now()
    return [_serialize_pantry_item(item, now=now) for item in items]


def get_user_pantry(
    *,
    user: User,
    include_empty: bool = False,
    category: str | None = None,
) -> dict[str, Any]:
    """
    Returns the user's pantry items structured by category, with stock/expiry
    indicators and summary counts.
    """
    items = _query_user_pantry_items(
        user=user,
        include_empty=include_empty,
        category=category,
    )
    now = timezone.now()

    target_categories = (
        [PantryCategory(category)] if category is not None else list(PantryCategory)
    )
    grouped: dict[str, list[dict[str, Any]]] = {
        cat.value: [] for cat in target_categories
    }

    low_stock_count = 0
    expired_count = 0
    for item in items:
        serialized = _serialize_pantry_item(item, now=now)
        if serialized["is_low_stock"]:
            low_stock_count += 1
        if serialized["is_expired"]:
            expired_count += 1
        grouped[item.category].append(serialized)

    categories = [
        {
            "category": cat.value,
            "label": str(cat.label),
            "count": len(grouped[cat.value]),
            "items": grouped[cat.value],
        }
        for cat in target_categories
    ]

    return {
        "user_id": str(user.id),
        "total_items": len(items),
        "low_stock_count": low_stock_count,
        "expired_count": expired_count,
        "categories": categories,
    }


@transaction.atomic
def add_pantry_items_from_text(*, user: User, text: str) -> list[PantryItem]:
    """
    Parses free-form pantry text using the configured LLM and stores the extracted items.
    """
    extracted = get_llm_port().extract_ticket_items(raw_text=text)
    default_expiry = timezone.now() + timedelta(days=7)

    created_items: list[PantryItem] = []
    for item in extracted.items:
        pantry_item = PantryItem.objects.create(
            user=user,
            name=item.name.strip()[:120],
            normalized_name=item.name.strip().lower()[:120],
            category=item.category,
            quantity=Decimal(str(item.quantity)),
            unit=item.unit,
            expires_at=default_expiry,
        )
        created_items.append(pantry_item)

    return created_items
