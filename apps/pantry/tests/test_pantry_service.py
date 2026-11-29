from datetime import timedelta
from decimal import Decimal
import pytest
from django.test import RequestFactory
from django.utils import timezone
from ninja.errors import HttpError
from apps.api.routers.pantry import get_pantry_endpoint, list_pantry_items_endpoint
from apps.pantry.models import PantryCategory, PantryItem, PantryUnit, User
from apps.pantry.services.pantry_service import (
    InvalidPantryCategoryError,
    get_user_pantry,
)


@pytest.fixture
def user(db):
    return User.objects.create(
        email="chef@example.com",
        name="Chef",
        password="hashed-password",
    )


@pytest.fixture
def other_user(db):
    return User.objects.create(
        email="other@example.com",
        name="Other",
        password="hashed-password",
    )


@pytest.mark.django_db
def test_get_user_pantry_empty(user):
    result = get_user_pantry(user=user)

    assert result["user_id"] == str(user.id)
    assert result["total_items"] == 0
    assert result["low_stock_count"] == 0
    assert result["expired_count"] == 0
    assert [cat["category"] for cat in result["categories"]] == [
        PantryCategory.PRODUCE,
        PantryCategory.DAIRY,
        PantryCategory.MEAT,
        PantryCategory.PANTRY,
    ]
    assert all(cat["count"] == 0 and cat["items"] == [] for cat in result["categories"])


@pytest.mark.django_db
def test_get_user_pantry_grouped_and_flags(user, other_user):
    now = timezone.now()
    PantryItem.objects.create(
        user=user,
        name="Leche",
        normalized_name="leche",
        category=PantryCategory.DAIRY,
        quantity=Decimal("1.00"),
        unit=PantryUnit.L,
        expires_at=now + timedelta(days=3),
        low_stock_threshold=Decimal("1.00"),
    )
    PantryItem.objects.create(
        user=user,
        name="Jitomate",
        normalized_name="jitomate",
        category=PantryCategory.PRODUCE,
        quantity=Decimal("5.00"),
        unit=PantryUnit.PCS,
        expires_at=now - timedelta(days=1),
        low_stock_threshold=Decimal("2.00"),
    )
    PantryItem.objects.create(
        user=user,
        name="Huevos",
        normalized_name="huevos",
        category=PantryCategory.PRODUCE,
        quantity=Decimal("0.00"),
        unit=PantryUnit.PCS,
        expires_at=now + timedelta(days=5),
    )
    PantryItem.objects.create(
        user=other_user,
        name="Arroz",
        normalized_name="arroz",
        category=PantryCategory.PANTRY,
        quantity=Decimal("2.00"),
        unit=PantryUnit.KG,
        expires_at=now + timedelta(days=30),
    )

    result = get_user_pantry(user=user)
    assert result["total_items"] == 2
    assert result["low_stock_count"] == 1
    assert result["expired_count"] == 1

    by_cat = {cat["category"]: cat for cat in result["categories"]}
    assert by_cat[PantryCategory.PRODUCE]["count"] == 1
    assert by_cat[PantryCategory.PRODUCE]["items"][0]["name"] == "Jitomate"
    assert by_cat[PantryCategory.PRODUCE]["items"][0]["is_expired"] is True
    assert by_cat[PantryCategory.PRODUCE]["items"][0]["is_low_stock"] is False

    assert by_cat[PantryCategory.DAIRY]["count"] == 1
    assert by_cat[PantryCategory.DAIRY]["items"][0]["name"] == "Leche"
    assert by_cat[PantryCategory.DAIRY]["items"][0]["is_low_stock"] is True
    assert by_cat[PantryCategory.DAIRY]["items"][0]["is_expired"] is False

    assert by_cat[PantryCategory.MEAT]["count"] == 0
    assert by_cat[PantryCategory.PANTRY]["count"] == 0

    with_empty = get_user_pantry(user=user, include_empty=True)
    assert with_empty["total_items"] == 3


@pytest.mark.django_db
def test_get_user_pantry_category_filter_and_validation(user):
    now = timezone.now()
    PantryItem.objects.create(
        user=user,
        name="Yogurt",
        normalized_name="yogurt",
        category=PantryCategory.DAIRY,
        quantity=Decimal("2.00"),
        unit=PantryUnit.PCS,
        expires_at=now + timedelta(days=4),
    )
    PantryItem.objects.create(
        user=user,
        name="Pollo",
        normalized_name="pollo",
        category=PantryCategory.MEAT,
        quantity=Decimal("1.00"),
        unit=PantryUnit.KG,
        expires_at=now + timedelta(days=2),
    )

    filtered = get_user_pantry(user=user, category=PantryCategory.DAIRY)
    assert filtered["total_items"] == 1
    assert len(filtered["categories"]) == 1
    assert filtered["categories"][0]["category"] == PantryCategory.DAIRY
    assert filtered["categories"][0]["items"][0]["name"] == "Yogurt"

    with pytest.raises(InvalidPantryCategoryError):
        get_user_pantry(user=user, category="INVALID")


@pytest.mark.django_db
def test_get_pantry_endpoint(user):
    PantryItem.objects.create(
        user=user,
        name="Manzana",
        normalized_name="manzana",
        category=PantryCategory.PRODUCE,
        quantity=Decimal("4.00"),
        unit=PantryUnit.PCS,
        expires_at=timezone.now() + timedelta(days=6),
    )
    request = RequestFactory().get("/api/pantry/")
    request.auth = user

    response = get_pantry_endpoint(request)
    assert response["total_items"] == 1
    assert response["categories"][0]["items"][0]["name"] == "Manzana"

    with pytest.raises(HttpError) as exc_info:
        get_pantry_endpoint(request, category="UNKNOWN")
    assert exc_info.value.status_code == 400


@pytest.mark.django_db
def test_list_pantry_items_endpoint(user):
    now = timezone.now()
    PantryItem.objects.create(
        user=user,
        name="Leche",
        normalized_name="leche",
        category=PantryCategory.DAIRY,
        quantity=Decimal("1.00"),
        unit=PantryUnit.L,
        expires_at=now + timedelta(days=2),
    )
    PantryItem.objects.create(
        user=user,
        name="Manzana",
        normalized_name="manzana",
        category=PantryCategory.PRODUCE,
        quantity=Decimal("4.00"),
        unit=PantryUnit.PCS,
        expires_at=now + timedelta(days=6),
    )
    request = RequestFactory().get("/api/v1/pantry/items/")
    request.auth = user

    items = list_pantry_items_endpoint(request)
    assert [item["name"] for item in items] == ["Leche", "Manzana"]

    dairy_items = list_pantry_items_endpoint(request, category=PantryCategory.DAIRY)
    assert [item["name"] for item in dairy_items] == ["Leche"]

    with pytest.raises(HttpError) as exc_info:
        list_pantry_items_endpoint(request, category="UNKNOWN")
    assert exc_info.value.status_code == 400
