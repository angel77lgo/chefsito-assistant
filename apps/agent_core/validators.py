from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any


@dataclass
class ValidationResult:
    is_valid: bool
    errors: list[str] = field(default_factory=list)
    missing_ingredients: list[dict[str, Any]] = field(default_factory=list)


def _norm(text: str) -> str:
    return " ".join(text.strip().lower().split())


def validate_meal_plan(
    *,
    ingredients: list[dict[str, Any]],
    pantry_snapshot: list[dict[str, Any]],
) -> ValidationResult:
    """
    Deterministic Python guardrail: verifies mathematically that every ingredient
    exists in pantry_snapshot with compatible unit and sufficient quantity.
    """
    errors: list[str] = []
    missing: list[dict[str, Any]] = []

    if not ingredients:
        errors.append("Meal plan must include at least one ingredient.")
        return ValidationResult(is_valid=False, errors=errors, missing_ingredients=missing)

    stock_map: dict[tuple[str, str], Decimal] = {}
    for item in pantry_snapshot:
        key = (_norm(item["name"]), _norm(item.get("unit", "pcs")))
        stock_map[key] = stock_map.get(key, Decimal("0")) + Decimal(str(item["quantity"]))

    for ing in ingredients:
        raw_name = ing.get("name", "")
        norm_name = _norm(raw_name)
        norm_unit = _norm(ing.get("unit", "pcs"))
        required = Decimal(str(ing.get("quantity", 0)))

        if required <= 0:
            errors.append(f"Ingredient '{raw_name}' has non-positive quantity {required}.")
            continue

        available = stock_map.get((norm_name, norm_unit), Decimal("0"))
        if available < required:
            deficit = required - available
            errors.append(
                f"Insufficient stock for '{raw_name}' ({norm_unit}): "
                f"requested {required}, available {available}."
            )
            missing.append(
                {
                    "name": raw_name,
                    "unit": norm_unit,
                    "requested": float(required),
                    "available": float(available),
                    "deficit": float(deficit),
                }
            )

    return ValidationResult(
        is_valid=len(errors) == 0,
        errors=errors,
        missing_ingredients=missing,
    )
