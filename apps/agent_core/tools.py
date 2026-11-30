from typing import Any, Optional
from uuid import UUID

from apps.pantry.models import User
from apps.pantry.services.stock_service import deduct_ingredients_for_recipe


def list_pantry_tool(user: User) -> list[dict[str, Any]]:
    from apps.pantry.services.pantry_service import list_user_pantry_items
    return list_user_pantry_items(user=user)


def add_pantry_items_tool(user: User, items, *, tracer=None):
    from apps.agent_core.llm_port import ExtractedTicketItem
    from apps.pantry.services.pantry_service import add_structured_pantry_items
    validated = [ExtractedTicketItem.model_validate(item) for item in items]
    return add_structured_pantry_items(user=user, items=validated, tracer=tracer)


def remove_or_consume_pantry_item_tool(user: User, name: str, quantity: float, unit: str, *, tracer=None):
    from apps.agent_core.llm_port import IngredientSpec
    item = IngredientSpec(name=name, quantity=quantity, unit=unit)
    return deduct_ingredients_for_recipe(user=user, ingredients=[item.model_dump()], tracer=tracer)


def suggest_meal_tool(user: User, meal_type="LUNCH", ingredient_names=None, *, llm_port=None,
                      tracer=None):
    from apps.agent_core.models import AgentRun, AgentRunType
    from apps.agent_core.meal_agent import execute_meal_plan_run
    context = {"source": "conversation", "meal_type": meal_type or "LUNCH",
               "ingredient_names": ingredient_names or []}
    if tracer:
        run = tracer.run
        run.trigger_context = {**context, **run.trigger_context,
                               "meal_type": context["meal_type"],
                               "ingredient_names": context["ingredient_names"]}
        run.save(update_fields=["trigger_context", "updated_at"])
        tracer.transition(
            to_state=run.current_state,
            reasoning_summary="Delegating selected action to meal planning.",
            metadata={"stage": "meal_input", "meal_type": context["meal_type"],
                      "ingredient_names": context["ingredient_names"]},
        )
    else:
        run = AgentRun.objects.create(
        user=user, run_type=AgentRunType.MEAL_PLAN,
        trigger_context=context,
        )
    result = execute_meal_plan_run(run_id=str(run.id), llm_port=llm_port)
    if tracer:
        tracer.run.refresh_from_db()
    return result


def confirm_dish_cooked_tool(
    *,
    user: User,
    recipe_id: Optional[UUID | str] = None,
    ingredients: Optional[list[dict[str, Any]]] = None,
    tracer=None,
) -> dict[str, Any]:
    """
    Deterministic agent tool invoked only after the user confirms they cooked
    the dish. Delegates all stock calculation and DB updates to
    `deduct_ingredients_for_recipe`.
    """
    return deduct_ingredients_for_recipe(
        user=user,
        recipe_id=recipe_id,
        ingredients=ingredients,
        tracer=tracer,
    )
