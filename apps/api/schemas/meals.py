from typing import Literal

from ninja import Schema
from pydantic import Field


class ManualMealIn(Schema):
    meal_type: str = Field(..., min_length=1, max_length=24)
    ingredient_names: list[str] | None = None


class ManualMealQueuedOut(Schema):
    run_id: str
    status: str
    meal_type: str
    created_at: str


class MealIngredientOut(Schema):
    name: str
    quantity: float
    unit: str


class MealSuggestionOut(Schema):
    id: str
    run_id: str
    meal_type: str
    title: str
    ingredients: list[MealIngredientOut]
    instructions: list[str]
    prep_time_minutes: int
    status: str
    cooked_at: str | None = None
    created_at: str


class ManualMealStatusOut(Schema):
    run_id: str
    status: Literal["pending", "ready", "needs_groceries", "failed"]
    meal: MealSuggestionOut | None
