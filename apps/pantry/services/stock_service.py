from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from apps.agent_core.models import AgentRunType, AgentState
from apps.agent_core.tracer import WorkflowTracer
from apps.pantry.models import MealStatus, MealSuggestion, PantryItem, PantryUnit, User


class MealNotFoundError(ValueError):
    """Raised when the meal suggestion does not exist or does not belong to the user."""


class MealAlreadyCookedError(ValueError):
    """Raised when attempting to deduct stock for a meal already marked as COOKED."""


class InvalidIngredientsPayloadError(ValueError):
    """Raised when neither recipe_id nor a valid ingredients list is provided."""


# Conversion factors to base unit within each compatible dimension
_UNIT_CONVERSIONS: dict[tuple[str, str], Decimal] = {
    (PantryUnit.G, PantryUnit.KG): Decimal("0.001"),
    (PantryUnit.KG, PantryUnit.G): Decimal("1000"),
    (PantryUnit.ML, PantryUnit.L): Decimal("0.001"),
    (PantryUnit.L, PantryUnit.ML): Decimal("1000"),
}


def _normalize_name(name: str) -> str:
    return " ".join(name.strip().lower().split())


def convert_unit(quantity: Decimal, from_unit: str, to_unit: str) -> Optional[Decimal]:
    """
    Converts quantity from `from_unit` to `to_unit` if both units are compatible.
    Returns None if units are incompatible (e.g., g vs ml or pcs).
    """
    src = from_unit.strip().lower()
    dst = to_unit.strip().lower()
    if src == dst:
        return quantity
    factor = _UNIT_CONVERSIONS.get((src, dst))
    if factor is None:
        return None
    return quantity * factor


def _parse_quantity(raw_qty: Any) -> Optional[Decimal]:
    try:
        qty = Decimal(str(raw_qty))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if qty <= Decimal("0"):
        return None
    return qty


@transaction.atomic
def deduct_ingredients_for_recipe(
    *,
    user: User,
    recipe_id: Optional[UUID | str] = None,
    ingredients: Optional[list[dict[str, Any]]] = None,
    tracer=None,
) -> dict[str, Any]:
    """
    Deterministically deducts recipe ingredients from the user's pantry inside an
    atomic transaction.

    - Validates that `recipe_id` (MealSuggestion) belongs to `user`.
    - Prevents double deduction if the meal is already marked COOKED.
    - Converts compatible units (g <-> kg, ml <-> l).
    - Clamps resulting stock at 0.00 (never negative).
    - Marks the MealSuggestion as COOKED when `recipe_id` is provided.
    """
    meal: Optional[MealSuggestion] = None
    if recipe_id is not None:
        meal = (
            MealSuggestion.objects.select_for_update()
            .filter(id=recipe_id, user=user)
            .first()
        )
        if meal is None:
            raise MealNotFoundError(
                f"MealSuggestion '{recipe_id}' not found for user '{user.id}'."
            )
        if meal.status == MealStatus.COOKED:
            raise MealAlreadyCookedError(
                f"MealSuggestion '{recipe_id}' is already marked as COOKED."
            )

    target_ingredients = ingredients if ingredients is not None else (meal.ingredients if meal else None)
    if not target_ingredients:
        raise InvalidIngredientsPayloadError(
            "A valid recipe_id with ingredients or an explicit ingredients list is required."
        )

    deducted: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    owns_completion = tracer is None
    if tracer is not None:
        pass
    elif meal and meal.run:
        tracer = WorkflowTracer.for_run(meal.run)
        tracer.transition(
            to_state=AgentState.COMMITTED,
            reasoning_summary=f"Usuario confirmó platillo '{meal.title}'. Descontando stock de ingredientes.",
            metadata={"recipe_id": str(meal.id)},
        )
    else:
        tracer = WorkflowTracer.start(
            user=user,
            run_type="STOCK_DEDUCTION",
            initial_state=AgentState.PERCEIVING,
            trigger_context={"source": "manual_action", "recipe_id": str(recipe_id) if recipe_id else None},
        )

    tracer.transition(
        to_state=tracer.run.current_state,
        reasoning_summary="Stock action validated; applying deductions.",
        metadata={"stage": "stock_validation", "recipe_id": str(meal.id) if meal else None,
                  "ingredient_count": len(target_ingredients), "validation": "passed"},
    )
    for entry in target_ingredients:
        if not isinstance(entry, dict):
            skipped.append({"reason": "invalid_entry", "entry": entry})
            continue

        raw_name = str(entry.get("name", "")).strip()
        raw_unit = str(entry.get("unit", "")).strip().lower()
        req_qty = _parse_quantity(entry.get("quantity"))

        if not raw_name or not raw_unit or req_qty is None:
            skipped.append({"name": raw_name, "reason": "invalid_ingredient_data"})
            continue

        norm_name = _normalize_name(raw_name)
        pantry_item = (
            PantryItem.objects.select_for_update()
            .filter(user=user, normalized_name=norm_name)
            .first()
        )

        if pantry_item is None:
            skipped.append({"name": raw_name, "reason": "not_in_pantry"})
            continue

        converted_qty = convert_unit(req_qty, raw_unit, pantry_item.unit)
        if converted_qty is None:
            skipped.append(
                {
                    "name": raw_name,
                    "reason": "incompatible_units",
                    "requested_unit": raw_unit,
                    "pantry_unit": pantry_item.unit,
                }
            )
            continue

        previous_qty = pantry_item.quantity
        raw_new_qty = (previous_qty - converted_qty).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        new_qty = max(Decimal("0.00"), raw_new_qty)
        actual_deducted = (previous_qty - new_qty).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        pantry_item.quantity = new_qty
        pantry_item.save(update_fields=["quantity", "updated_at"])

        deducted.append(
            {
                "pantry_item_id": str(pantry_item.id),
                "name": pantry_item.name,
                "unit": pantry_item.unit,
                "previous_quantity": str(previous_qty),
                "deducted_quantity": str(actual_deducted),
                "new_quantity": str(new_qty),
            }
        )

    if meal is not None:
        meal.status = MealStatus.COOKED
        meal.cooked_at = timezone.now()
        meal.save(update_fields=["status", "cooked_at"])

    tracer.transition(
        to_state=tracer.run.current_state,
        reasoning_summary="Stock changes persisted.",
        metadata={"stage": "stock_persistence", "deducted": deducted,
                  "skipped": [{"name": s.get("name"), "reason": s["reason"]} for s in skipped],
                  "recipe_id": str(meal.id) if meal else None,
                  "status": meal.status if meal else None},
    )
    if owns_completion:
        tracer.complete(
        reasoning_summary=f"Stock actualizado. Descontados: {len(deducted)}, omitidos: {len(skipped)}.",
        final_output={"deducted": deducted, "skipped": skipped},
        metadata={"stage": "operation_completion"},
        )

    return {
        "recipe_id": str(meal.id) if meal else None,
        "status": meal.status if meal else None,
        "deducted": deducted,
        "skipped": skipped,
    }
