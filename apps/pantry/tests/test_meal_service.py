from datetime import timedelta
from decimal import Decimal
import pytest
from django.test import RequestFactory
from django.utils import timezone
from ninja.errors import HttpError
from apps.agent_core.llm_port import DeterministicMockLLMPort
from apps.api.routers.meals import create_manual_meal_endpoint
from apps.api.schemas.meals import ManualMealIn
from apps.pantry.models import MealStatus, MealType, PantryCategory, PantryItem, PantryUnit, User
from apps.pantry.services.meal_service import (
    EmptyPantryError,
    InvalidMealTypeError,
    MissingRequestedIngredientsError,
    create_manual_meal,
)


@pytest.fixture
def user(db):
    return User.objects.create(
        email="mealchef@example.com",
        name="Meal Chef",
        password="hashed-password",
    )


@pytest.mark.django_db
def test_create_manual_meal_uses_all_pantry_when_no_ingredients_specified(user):
    now = timezone.now()
    PantryItem.objects.create(
        user=user,
        name="Huevo",
        normalized_name="huevo",
        category=PantryCategory.PRODUCE,
        quantity=Decimal("6.00"),
        unit=PantryUnit.PCS,
        expires_at=now + timedelta(days=2),
    )
    PantryItem.objects.create(
        user=user,
        name="Leche",
        normalized_name="leche",
        category=PantryCategory.DAIRY,
        quantity=Decimal("1.00"),
        unit=PantryUnit.L,
        expires_at=now + timedelta(days=5),
    )

    suggestion = create_manual_meal(
        user=user,
        meal_type="desayuno",
        llm_port=DeterministicMockLLMPort(),
    )

    assert suggestion.meal_type == MealType.BREAKFAST
    assert suggestion.status == MealStatus.SUGGESTED
    assert suggestion.ingredients[0]["name"] == "Huevo"


@pytest.mark.django_db
def test_create_manual_meal_filters_to_requested_ingredients(user):
    now = timezone.now()
    PantryItem.objects.create(
        user=user,
        name="Huevo",
        normalized_name="huevo",
        category=PantryCategory.PRODUCE,
        quantity=Decimal("6.00"),
        unit=PantryUnit.PCS,
        expires_at=now + timedelta(days=1),
    )
    PantryItem.objects.create(
        user=user,
        name="Pollo",
        normalized_name="pollo",
        category=PantryCategory.MEAT,
        quantity=Decimal("1.00"),
        unit=PantryUnit.KG,
        expires_at=now + timedelta(days=4),
    )

    suggestion = create_manual_meal(
        user=user,
        meal_type="cena",
        ingredient_names=["Pollo"],
        llm_port=DeterministicMockLLMPort(),
    )

    assert suggestion.meal_type == MealType.DINNER
    assert suggestion.ingredients[0]["name"] == "Pollo"


@pytest.mark.django_db
def test_create_manual_meal_validations(user):
    with pytest.raises(InvalidMealTypeError):
        create_manual_meal(user=user, meal_type="merienda")

    with pytest.raises(EmptyPantryError):
        create_manual_meal(user=user, meal_type="comida")

    PantryItem.objects.create(
        user=user,
        name="Arroz",
        normalized_name="arroz",
        category=PantryCategory.PANTRY,
        quantity=Decimal("1.00"),
        unit=PantryUnit.KG,
        expires_at=timezone.now() + timedelta(days=30),
    )

    with pytest.raises(MissingRequestedIngredientsError):
        create_manual_meal(
            user=user,
            meal_type="LUNCH",
            ingredient_names=["Arroz", "Salmón"],
        )


@pytest.mark.django_db
def test_create_manual_meal_endpoint(user, monkeypatch):
    PantryItem.objects.create(
        user=user,
        name="Jitomate",
        normalized_name="jitomate",
        category=PantryCategory.PRODUCE,
        quantity=Decimal("4.00"),
        unit=PantryUnit.PCS,
        expires_at=timezone.now() + timedelta(days=3),
    )

    dispatched_run_ids: list[str] = []
    monkeypatch.setattr(
        "apps.pantry.services.meal_service.plan_meal_task.delay",
        lambda run_id: dispatched_run_ids.append(run_id),
    )

    request = RequestFactory().post("/api/v1/meals/manual/")
    request.auth = user

    status_code, data = create_manual_meal_endpoint(
        request,
        ManualMealIn(meal_type="comida", ingredient_names=["jitomate"]),
    )
    assert status_code == 202
    assert data["meal_type"] == MealType.LUNCH
    assert data["status"] == "IDLE"
    assert dispatched_run_ids == [data["run_id"]]

    with pytest.raises(HttpError) as exc_info:
        create_manual_meal_endpoint(request, ManualMealIn(meal_type="invalid"))
    assert exc_info.value.status_code == 400


@pytest.mark.django_db
def test_manual_meal_completion_creates_reusable_notification(user):
    from apps.agent_core.models import ChannelCommunication, CommunicationChannel
    from apps.agent_core.notifications import notify_user

    standalone = notify_user(
        user_id=user.id,
        content="Notificación directa",
        metadata={"kind": "test"},
    )
    assert standalone.channel == CommunicationChannel.WEB_PANEL
    assert standalone.related_run is None

    PantryItem.objects.create(
        user=user,
        name="Avena",
        normalized_name="avena",
        category=PantryCategory.PANTRY,
        quantity=Decimal("500.00"),
        unit=PantryUnit.G,
        expires_at=timezone.now() + timedelta(days=20),
    )

    suggestion = create_manual_meal(
        user=user,
        meal_type="desayuno",
        llm_port=DeterministicMockLLMPort(),
    )

    notification = ChannelCommunication.objects.get(related_meal=suggestion)
    assert notification.user_id == user.id
    assert notification.related_run_id == suggestion.run_id
    assert notification.metadata["source"] == "manual"
    assert notification.metadata["meal_type"] == MealType.BREAKFAST


@pytest.mark.django_db
def test_list_meal_history_and_endpoint(user):
    from apps.agent_core.models import AgentRun, AgentRunType
    from apps.api.routers.meals import list_meal_history_endpoint
    from apps.pantry.models import MealSuggestion

    other_user = User.objects.create(
        email="othermeal@example.com",
        name="Other",
        password="hashed-password",
    )
    run = AgentRun.objects.create(user=user, run_type=AgentRunType.MEAL_PLAN)
    other_run = AgentRun.objects.create(user=other_user, run_type=AgentRunType.MEAL_PLAN)

    first = MealSuggestion.objects.create(
        user=user,
        run=run,
        meal_type=MealType.BREAKFAST,
        title="Huevos revueltos",
        ingredients=[{"name": "Huevo", "quantity": 2, "unit": "pcs"}],
        instructions=["Batir y cocinar."],
        prep_time_minutes=10,
        status=MealStatus.COOKED,
    )
    second = MealSuggestion.objects.create(
        user=user,
        run=run,
        meal_type=MealType.DINNER,
        title="Ensalada rápida",
        ingredients=[{"name": "Jitomate", "quantity": 2, "unit": "pcs"}],
        instructions=["Picar y servir."],
        prep_time_minutes=5,
        status=MealStatus.SUGGESTED,
    )
    MealSuggestion.objects.create(
        user=other_user,
        run=other_run,
        meal_type=MealType.LUNCH,
        title="Receta ajena",
        ingredients=[{"name": "Arroz", "quantity": 100, "unit": "g"}],
        instructions=["Hervir."],
        prep_time_minutes=20,
    )

    request = RequestFactory().get("/api/v1/meals/")
    request.auth = user

    all_items = list_meal_history_endpoint(request)
    assert [item["id"] for item in all_items] == [str(second.id), str(first.id)]

    dinner_items = list_meal_history_endpoint(request, meal_type="cena")
    assert [item["id"] for item in dinner_items] == [str(second.id)]

    cooked_items = list_meal_history_endpoint(request, status="cooked")
    assert [item["id"] for item in cooked_items] == [str(first.id)]

    paged = list_meal_history_endpoint(request, limit=1, offset=1)
    assert [item["id"] for item in paged] == [str(first.id)]

    with pytest.raises(HttpError) as exc_info:
        list_meal_history_endpoint(request, status="UNKNOWN")
    assert exc_info.value.status_code == 400


def test_validate_meal_plan_converts_compatible_units():
    from apps.agent_core.validators import validate_meal_plan

    pantry = [
        {"name": "leche", "quantity": 1.0, "unit": "l"},
        {"name": "pollo", "quantity": 1.0, "unit": "kg"},
    ]
    ingredients = [
        {"name": "leche", "quantity": 200.0, "unit": "ml"},
        {"name": "pollo", "quantity": 500.0, "unit": "g"},
    ]
    result = validate_meal_plan(ingredients=ingredients, pantry_snapshot=pantry)
    assert result.is_valid is True
    assert result.errors == []
