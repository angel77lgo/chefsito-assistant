from typing import Any, Optional
from uuid import UUID

from apps.pantry.models import User
from apps.pantry.services.stock_service import deduct_ingredients_for_recipe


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
