from typing import Any, Optional
from uuid import UUID

from apps.pantry.models import User
from apps.pantry.services.stock_service import deduct_ingredients_for_recipe


def list_pantry_tool(user: User) -> list[dict[str, Any]]:
    from apps.pantry.services.pantry_service import list_user_pantry_items
    return list_user_pantry_items(user=user)


def add_pantry_items_tool(user: User, items):
    from apps.agent_core.llm_port import ExtractedTicketItem
    from apps.pantry.services.pantry_service import add_structured_pantry_items
    validated = [ExtractedTicketItem.model_validate(item) for item in items]
    return add_structured_pantry_items(user=user, items=validated)


def remove_or_consume_pantry_item_tool(user: User, name: str, quantity: float, unit: str):
    from apps.agent_core.llm_port import IngredientSpec
    item = IngredientSpec(name=name, quantity=quantity, unit=unit)
    return deduct_ingredients_for_recipe(user=user, ingredients=[item.model_dump()])


def suggest_meal_tool(user: User, meal_type="LUNCH", ingredient_names=None, *, llm_port=None):
    from apps.agent_core.models import AgentRun, AgentRunType
    from apps.agent_core.meal_agent import execute_meal_plan_run
    run = AgentRun.objects.create(
        user=user, run_type=AgentRunType.MEAL_PLAN,
        trigger_context={"source": "conversation", "meal_type": meal_type or "LUNCH",
                         "ingredient_names": ingredient_names or []},
    )
    return execute_meal_plan_run(run_id=str(run.id), llm_port=llm_port)


def confirm_dish_cooked_tool(
    *,
    user: User,
    recipe_id: Optional[UUID | str] = None,
    ingredients: Optional[list[dict[str, Any]]] = None,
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
    )
