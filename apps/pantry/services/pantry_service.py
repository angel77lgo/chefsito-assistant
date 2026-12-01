import time
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from apps.agent_core.llm_port import get_llm_port
from apps.agent_core.models import AgentRunType, AgentState
from apps.agent_core.tracer import WorkflowTracer
from apps.pantry.models import PantryCategory, PantryItem, User


class InvalidPantryCategoryError(ValueError):
    """Raised when an unknown pantry category filter is provided."""


def available_pantry_items(*, user_id: UUID | str) -> QuerySet[PantryItem]:
    return PantryItem.objects.filter(user_id=user_id, quantity__gt=0)


def normalize_ingredient_names(names: list[str] | None) -> list[str]:
    return [" ".join(name.lower().split()) for name in names or [] if name and name.strip()]


def fresh_pantry_snapshot(user: User) -> list[dict[str, Any]]:
    items = available_pantry_items(user_id=user.pk).filter(
        expires_at__gte=timezone.now(),
    ).order_by("expires_at", "id")
    return [
        {
            "name": item.name,
            "quantity": float(item.quantity),
            "unit": item.unit,
            "expires_at": item.expires_at.isoformat(),
            "category": item.category,
        }
        for item in items
    ]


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

    queryset = (
        PantryItem.objects.filter(user=user)
        if include_empty else available_pantry_items(user_id=user.pk)
    )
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


def add_pantry_items_from_text(*, user: User, text: str) -> list[PantryItem]:
    """
    Parses free-form pantry text using the configured LLM and creates or updates
    (increments quantity) the extracted items in the user's pantry.
    Traces the workflow using WorkflowTracer.
    """
    tracer = WorkflowTracer.start(
        user=user,
        run_type=AgentRunType.INGESTION,
        initial_state=AgentState.PERCEIVING,
        trigger_context={"source": "text", "raw_length": len(text)},
    )
    try:
        return _ingest_pantry_text(user=user, text=text, tracer=tracer)
    except Exception:
        tracer.run.refresh_from_db()
        tracer.fail(
            error_reason="Pantry text ingestion failed.",
            metadata={"stage": "operation_failure"},
        )
        raise


@transaction.atomic
def _ingest_pantry_text(*, user, text, tracer):
    t0 = time.perf_counter()
    extracted = get_llm_port().extract_ticket_items(raw_text=text)
    latency_ms = int((time.perf_counter() - t0) * 1000)

    tracer.transition(
        from_state=AgentState.IDLE,
        to_state=AgentState.PERCEIVING,
        reasoning_summary=f"Extracción de {len(extracted.items)} ingredientes desde texto vía LLM.",
        metadata={"stage": "pantry_extraction", "item_count": len(extracted.items)},
        latency_ms=latency_ms,
    )

    saved_items = add_structured_pantry_items(user=user, items=extracted.items, tracer=tracer)

    tracer.complete(
        reasoning_summary=f"{len(saved_items)} ingredientes guardados/actualizados en base de datos.",
        metadata={"stage": "operation_completion", "saved_count": len(saved_items)},
        final_output={"status": "success", "items_count": len(saved_items),
                      "items": [item.name for item in saved_items]},
    )
    return saved_items


@transaction.atomic
def add_structured_pantry_items(*, user: User, items, tracer=None) -> list[PantryItem]:
    """Persist already validated extracted items without a second LLM call."""
    default_expiry = timezone.now() + timedelta(days=7)
    if tracer:
        tracer.transition(
            to_state=tracer.run.current_state,
            reasoning_summary="Pantry items validated; applying seven-day default expiry.",
            metadata={"stage": "pantry_validation", "validation": "passed",
                      "expiry_policy": "default_seven_days",
                      "expires_at": default_expiry.isoformat()},
        )
    saved_items: list[PantryItem] = []
    results = []
    for item in items:
        name = item.name.strip()[:120]
        normalized_name = " ".join(name.lower().split())[:120]
        added_qty = Decimal(str(item.quantity))

        existing = (
            PantryItem.objects.select_for_update()
            .filter(user=user, normalized_name=normalized_name, unit=item.unit)
            .first()
        )
        if existing is not None:
            existing.quantity += added_qty
            existing.name = name
            existing.category = item.category
            existing.expires_at = default_expiry
            existing.save(
                update_fields=["quantity", "name", "category", "expires_at", "updated_at"]
            )
            saved_items.append(existing)
        else:
            pantry_item = PantryItem.objects.create(
                user=user,
                name=name,
                normalized_name=normalized_name,
                category=item.category,
                quantity=added_qty,
                unit=item.unit,
                expires_at=default_expiry,
            )
            saved_items.append(pantry_item)
        saved = saved_items[-1]
        results.append({
            "id": str(saved.id), "operation": "updated" if existing else "created",
            "name": saved.name, "normalized_name": saved.normalized_name,
            "added_quantity": str(added_qty), "quantity": str(saved.quantity),
            "unit": saved.unit, "category": saved.category,
            "expires_at": saved.expires_at.isoformat(),
        })

    if tracer:
        tracer.transition(
            to_state=AgentState.VERIFYING,
            reasoning_summary="Pantry database changes saved.",
            metadata={"stage": "pantry_persistence", "items": results,
                      "saved_count": len(saved_items)},
        )
    return saved_items
