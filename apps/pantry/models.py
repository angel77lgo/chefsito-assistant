import uuid
from decimal import Decimal
from datetime import time
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import F, Q


class PantryCategory(models.TextChoices):
    PRODUCE = "PRODUCE", "Frutas, Verduras y Huevo"
    DAIRY = "DAIRY", "Lácteos y Refrigerados"
    MEAT = "MEAT", "Carnes y Proteínas"
    PANTRY = "PANTRY", "Abarrotes y Secos"


class PantryUnit(models.TextChoices):
    G = "g", "Gramos"
    ML = "ml", "Mililitros"
    PCS = "pcs", "Piezas"


class MealType(models.TextChoices):
    BREAKFAST = "BREAKFAST", "Breakfast"
    LUNCH = "LUNCH", "Lunch"
    DINNER = "DINNER", "Dinner"


class MealStatus(models.TextChoices):
    SUGGESTED = "SUGGESTED", "Suggested"
    COOKED = "COOKED", "Cooked"
    REJECTED = "REJECTED", "Rejected"
    EXPIRED = "EXPIRED", "Expired"


def default_audit_days() -> list[str]:
    return ["MON", "THU"]


def default_meal_times() -> dict[str, str]:
    return {"BREAKFAST": "09:00", "LUNCH": "14:00", "DINNER": "20:00"}


class PantryItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    normalized_name = models.CharField(max_length=120, unique=True)
    category = models.CharField(
        max_length=16,
        choices=PantryCategory.choices,
        default=PantryCategory.PANTRY,
    )
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    unit = models.CharField(max_length=8, choices=PantryUnit.choices)
    expires_at = models.DateTimeField()
    low_stock_threshold = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("1.00")
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "pantry_items"
        indexes = [
            models.Index(fields=["category"], name="idx_pantry_items_category"),
            models.Index(
                fields=["expires_at"],
                name="idx_pantry_items_expires_at",
                condition=Q(quantity__gt=Decimal("0.00")),
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gte=Decimal("0.00")),
                name="pantry_item_quantity_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(low_stock_threshold__gte=Decimal("0.00")),
                name="pantry_item_threshold_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.quantity} {self.unit})"


class UserPreference(models.Model):
    id = models.SmallIntegerField(primary_key=True, default=1)
    audit_days = models.JSONField(default=default_audit_days)
    audit_time = models.TimeField(default=time(8, 0, 0))
    meal_times = models.JSONField(default=default_meal_times)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "user_preferences"
        constraints = [
            models.CheckConstraint(
                condition=Q(id=1),
                name="user_preferences_singleton",
            )
        ]

    def __str__(self) -> str:
        return "UserPreference(singleton)"


class MealSuggestion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(
        "agent_core.AgentRun",
        on_delete=models.CASCADE,
        db_column="run_id",
        related_name="meal_suggestions",
    )
    meal_type = models.CharField(max_length=16, choices=MealType.choices)
    title = models.CharField(max_length=200)
    ingredients = models.JSONField(default=list)
    instructions = models.JSONField(default=list)
    prep_time_minutes = models.IntegerField(default=20)
    status = models.CharField(
        max_length=16,
        choices=MealStatus.choices,
        default=MealStatus.SUGGESTED,
    )
    cooked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "meal_suggestions"
        indexes = [
            models.Index(fields=["meal_type"], name="idx_meal_suggestions_meal_type"),
            models.Index(fields=["status"], name="idx_meal_suggestions_status"),
            models.Index(fields=["-created_at"], name="idx_meal_suggestions_created_at"),
            GinIndex(fields=["ingredients"], name="idx_meal_suggestions_ingredients_gin"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(prep_time_minutes__gt=0),
                name="meal_prep_time_positive",
            )
        ]

    def __str__(self) -> str:
        return f"{self.title} [{self.status}]"
