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
