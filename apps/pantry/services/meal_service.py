from decimal import Decimal
from typing import Any, Optional
from uuid import UUID

from pydantic import ValidationError

from apps.agent_core.llm_port import LLMPort, MealPlanSchema
from apps.agent_core.meal_agent import execute_meal_plan_run
from apps.agent_core.models import AgentRun, AgentRunType, AgentState
from apps.agent_core.tasks import plan_meal_task
from apps.pantry.models import MealStatus, MealSuggestion, MealType, PantryItem, User

_MEAL_TYPE_ALIASES: dict[str, MealType] = {
    "breakfast": MealType.BREAKFAST,
    "desayuno": MealType.BREAKFAST,
    "lunch": MealType.LUNCH,
    "comida": MealType.LUNCH,
    "almuerzo": MealType.LUNCH,
    "dinner": MealType.DINNER,
    "cena": MealType.DINNER,
}


class InvalidMealTypeError(ValueError):
    """Raised when meal_type is not a supported meal type."""


class InvalidMealStatusError(ValueError):
    """Raised when status is not a supported MealStatus."""


class EmptyPantryError(ValueError):
    """Raised when the user has no available pantry items."""


class MissingRequestedIngredientsError(ValueError):
    """Raised when one or more requested ingredients are not available in the pantry."""


class MealGenerationError(RuntimeError):
    """Raised when the meal agent cannot produce a valid meal suggestion."""


def _normalize_meal_type(meal_type: str) -> MealType:
    key = meal_type.strip().lower()
    if key in _MEAL_TYPE_ALIASES:
        return _MEAL_TYPE_ALIASES[key]
    raise InvalidMealTypeError(
        f"Invalid meal_type '{meal_type}'. Expected BREAKFAST/desayuno, LUNCH/comida, or DINNER/cena."
    )


def _prepare_manual_meal_run(
    *,
    user: User,
    meal_type: str,
    ingredient_names: Optional[list[str]] = None,
) -> AgentRun:
    resolved_meal_type = _normalize_meal_type(meal_type)
    available_names = set(
        PantryItem.objects.filter(user=user, quantity__gt=Decimal("0.00"))
        .values_list("normalized_name", flat=True)
    )

    if not available_names:
        raise EmptyPantryError("Tu despensa está vacía. Agrega ingredientes primero.")

    normalized_requested: list[str] = []
    if ingredient_names:
        normalized_requested = [
            " ".join(name.strip().lower().split())
            for name in ingredient_names
            if name and name.strip()
        ]
        missing = [name for name in normalized_requested if name not in available_names]
        if missing:
            raise MissingRequestedIngredientsError(
                f"Ingredientes no disponibles en tu despensa: {', '.join(missing)}."
            )

    return AgentRun.objects.create(
        user=user,
        run_type=AgentRunType.MEAL_PLAN,
        trigger_context={
            "source": "manual",
            "meal_type": resolved_meal_type.value,
            "ingredient_names": normalized_requested or None,
        },
    )


def enqueue_manual_meal(
    *,
    user: User,
    meal_type: str,
    ingredient_names: Optional[list[str]] = None,
) -> AgentRun:
    """
    Validates meal_type and pantry availability, creates an AgentRun, and dispatches
    meal generation to Celery in the background.
    """
    run = _prepare_manual_meal_run(
        user=user,
        meal_type=meal_type,
        ingredient_names=ingredient_names,
    )
    plan_meal_task.delay(str(run.id))
    return run


def create_manual_meal(
    *,
    user: User,
    meal_type: str,
    ingredient_names: Optional[list[str]] = None,
    llm_port: Optional[LLMPort] = None,
) -> MealSuggestion:
    """
    Synchronously generates and stores a MealSuggestion for the given meal_type.
    If ingredient_names is provided, restricts planning to those available pantry items;
    otherwise uses all available items in the user's pantry.
    """
    run = _prepare_manual_meal_run(
        user=user,
        meal_type=meal_type,
        ingredient_names=ingredient_names,
    )

    completed_run = execute_meal_plan_run(run_id=str(run.id), llm_port=llm_port)
    if completed_run.current_state != AgentState.COMMITTED or not completed_run.final_output:
        errors = (completed_run.final_output or {}).get("errors") or []
        detail = "; ".join(errors) if errors else (completed_run.error_reason or "No se pudo generar el platillo.")
        raise MealGenerationError(detail)

    return MealSuggestion.objects.get(id=completed_run.final_output["suggestion_id"])


def _serialize_meal(suggestion: MealSuggestion) -> dict[str, Any]:
    return {
        "id": str(suggestion.id),
        "run_id": str(suggestion.run_id),
        "meal_type": suggestion.meal_type,
        "title": suggestion.title,
        "ingredients": suggestion.ingredients,
        "instructions": suggestion.instructions,
        "prep_time_minutes": suggestion.prep_time_minutes,
        "status": suggestion.status,
        "cooked_at": suggestion.cooked_at.isoformat() if suggestion.cooked_at else None,
        "created_at": suggestion.created_at.isoformat(),
    }


def _has_complete_recipe(suggestion: MealSuggestion) -> bool:
    try:
        recipe = MealPlanSchema(
            title=suggestion.title,
            ingredients=suggestion.ingredients,
            instructions=suggestion.instructions,
            prep_time_minutes=suggestion.prep_time_minutes,
        )
    except ValidationError:
        return False
    return (
        bool(recipe.title.strip())
        and all(ingredient.name.strip() for ingredient in recipe.ingredients)
        and all(step.strip() for step in recipe.instructions)
    )


def get_manual_meal_status(*, user: User, run_id: str) -> dict[str, Any] | None:
    try:
        run_uuid = UUID(run_id)
    except ValueError:
        return None

    run = AgentRun.objects.filter(
        id=run_uuid,
        user=user,
        run_type=AgentRunType.MEAL_PLAN,
        trigger_context__source="manual",
    ).first()
    if run is None:
        return None

    meal = None
    if run.current_state == AgentState.COMMITTED:
        suggestion = MealSuggestion.objects.filter(
            user=user, run=run,
        ).order_by("-created_at", "-id").first()
        if suggestion is not None and _has_complete_recipe(suggestion):
            status = "ready"
            meal = _serialize_meal(suggestion)
        else:
            status = "failed"
    elif run.current_state == AgentState.NEEDS_GROCERIES:
        status = "needs_groceries"
    elif run.current_state == AgentState.FAILED:
        status = "failed"
    else:
        status = "pending"

    return {"run_id": str(run.id), "status": status, "meal": meal}


def list_user_meal_history(
    *,
    user: User,
    meal_type: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """
    Returns the user's generated MealSuggestion history ordered from newest to oldest,
    with optional meal_type and status filters and pagination.
    """
    queryset = MealSuggestion.objects.filter(user=user)

    if meal_type is not None:
        queryset = queryset.filter(meal_type=_normalize_meal_type(meal_type).value)

    if status is not None:
        normalized_status = status.strip().upper()
        if normalized_status not in MealStatus.values:
            raise InvalidMealStatusError(
                f"Invalid status '{status}'. Expected one of: {', '.join(MealStatus.values)}."
            )
        queryset = queryset.filter(status=normalized_status)

    safe_offset = max(0, offset)
    safe_limit = max(1, min(limit, 100))
    suggestions = queryset.order_by("-created_at", "-id")[safe_offset : safe_offset + safe_limit]

    return [_serialize_meal(suggestion) for suggestion in suggestions]
