from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from apps.agent_core.models import AgentRun, AgentRunType
from apps.agent_core.tools import confirm_dish_cooked_tool
from apps.pantry.models import MealStatus, MealSuggestion, MealType, PantryItem, PantryUnit, User
from apps.pantry.services.stock_service import (
    MealAlreadyCookedError,
    MealNotFoundError,
    deduct_ingredients_for_recipe,
)


@pytest.mark.django_db
def test_deduct_ingredients_converts_units_and_clamps_to_zero():
    user = User.objects.create(email="chef@example.com", name="Chef", password="secret")
    expires = timezone.now() + timedelta(days=5)

    flour = PantryItem.objects.create(
        user=user,
        name="Harina",
        normalized_name="harina",
        quantity=Decimal("1.00"),
        unit=PantryUnit.KG,
        expires_at=expires,
    )
    milk = PantryItem.objects.create(
        user=user,
        name="Leche",
        normalized_name="leche",
        quantity=Decimal("200.00"),
        unit=PantryUnit.ML,
        expires_at=expires,
    )

    run = AgentRun.objects.create(user=user, run_type=AgentRunType.MEAL_PLAN)
    meal = MealSuggestion.objects.create(
        user=user,
        run=run,
        meal_type=MealType.BREAKFAST,
        title="Hotcakes",
        ingredients=[
            {"name": "Harina", "quantity": 250, "unit": "g"},
            {"name": "Leche", "quantity": 0.5, "unit": "l"},
        ],
    )

    result = confirm_dish_cooked_tool(user=user, recipe_id=str(meal.id))

    flour.refresh_from_db()
    milk.refresh_from_db()
    meal.refresh_from_db()

    assert flour.quantity == Decimal("0.75")
    assert milk.quantity == Decimal("0.00")
    assert meal.status == MealStatus.COOKED
    assert meal.cooked_at is not None
    assert len(result["deducted"]) == 2
    assert result["skipped"] == []


@pytest.mark.django_db
def test_deduct_ingredients_rejects_other_user_and_double_cook():
    owner = User.objects.create(email="owner@example.com", name="Owner", password="secret")
    other = User.objects.create(email="other@example.com", name="Other", password="secret")
    expires = timezone.now() + timedelta(days=5)

    PantryItem.objects.create(
        user=owner,
        name="Huevo",
        normalized_name="huevo",
        quantity=Decimal("6.00"),
        unit=PantryUnit.PCS,
        expires_at=expires,
    )
    run = AgentRun.objects.create(user=owner, run_type=AgentRunType.MEAL_PLAN)
    meal = MealSuggestion.objects.create(
        user=owner,
        run=run,
        meal_type=MealType.BREAKFAST,
        title="Huevo revuelto",
        ingredients=[{"name": "Huevo", "quantity": 2, "unit": "pcs"}],
    )

    with pytest.raises(MealNotFoundError):
        deduct_ingredients_for_recipe(user=other, recipe_id=meal.id)

    deduct_ingredients_for_recipe(user=owner, recipe_id=meal.id)

    with pytest.raises(MealAlreadyCookedError):
        deduct_ingredients_for_recipe(user=owner, recipe_id=meal.id)
