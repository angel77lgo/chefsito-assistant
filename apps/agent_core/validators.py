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


_UNIT_TO_BASE: dict[str, tuple[str, Decimal]] = {
    "g": ("g", Decimal("1")),
    "kg": ("g", Decimal("1000")),
    "ml": ("ml", Decimal("1")),
    "l": ("ml", Decimal("1000")),
    "pcs": ("pcs", Decimal("1")),
}


def _to_base_unit(quantity: Decimal, unit: str) -> tuple[str, Decimal]:
    base_unit, factor = _UNIT_TO_BASE.get(unit, (unit, Decimal("1")))
    return base_unit, quantity * factor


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
        norm_unit = _norm(item.get("unit", "pcs"))
        base_unit, base_qty = _to_base_unit(Decimal(str(item["quantity"])), norm_unit)
        key = (_norm(item["name"]), base_unit)
        stock_map[key] = stock_map.get(key, Decimal("0")) + base_qty

    for ing in ingredients:
        raw_name = ing.get("name", "")
        norm_name = _norm(raw_name)
        norm_unit = _norm(ing.get("unit", "pcs"))
        required = Decimal(str(ing.get("quantity", 0)))

        if required <= 0:
            errors.append(f"Ingredient '{raw_name}' has non-positive quantity {required}.")
            continue

        base_unit, required_base = _to_base_unit(required, norm_unit)
        available_base = stock_map.get((norm_name, base_unit), Decimal("0"))
        if available_base < required_base:
            _, factor = _UNIT_TO_BASE.get(norm_unit, (norm_unit, Decimal("1")))
            available_in_req_unit = available_base / factor
            deficit = required - available_in_req_unit
            errors.append(
                f"Insufficient stock for '{raw_name}' ({norm_unit}): "
                f"requested {required}, available {available_in_req_unit}."
            )
            missing.append(
                {
                    "name": raw_name,
                    "unit": norm_unit,
                    "requested": float(required),
                    "available": float(available_in_req_unit),
                    "deficit": float(deficit),
                }
            )

    return ValidationResult(
        is_valid=len(errors) == 0,
        errors=errors,
        missing_ingredients=missing,
    )


def validate_dietary_preferences(
    ingredients: list[dict[str, Any]],
    preferences: dict[str, Any],
    pantry_snapshot: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Deterministic guardrail that verifies ingredients against dietary restrictions and dislikes."""
    names = [" ".join(str(i.get("name", "")).lower().split()) for i in ingredients]
    errors: list[str] = []
    restrictions = {
        "-".join(str(r).lower().replace("_", " ").split())
        for r in preferences.get("dietary_restrictions", [])
    }

    def has_any(terms: tuple[str, ...]) -> bool:
        return any(term in name for term in terms for name in names)

    meat_terms = (
        "pollo", "pavo", "res", "cerdo", "carne", "pescado", "fish", "meat",
        "marisco", "camarón", "atun", "atún", "jamón", "salchicha",
    )
    dairy_terms = ("leche", "queso", "yogur", "yogurt", "crema", "mantequilla", "dairy")
    egg_terms = ("huevo", "egg")
    gluten_terms = ("trigo", "harina", "pan", "pasta", "cebada", "centeno", "gluten")
    categories_by_name = {
        " ".join(str(item.get("name", "")).lower().split()): item.get("category")
        for item in pantry_snapshot or []
    }
    recipe_categories = {
        categories_by_name.get(" ".join(str(item.get("name", "")).lower().split()))
        for item in ingredients
    }
    if restrictions & {"vegetarian", "vegetariano", "vegetariana"} and (
        has_any(meat_terms) or "MEAT" in recipe_categories
    ):
        errors.append("La receta no cumple la restricción vegetariana.")
    if restrictions & {"vegan", "vegano", "vegana"} and (
        has_any(meat_terms + dairy_terms + egg_terms)
        or recipe_categories & {"MEAT", "DAIRY"}
    ):
        errors.append("La receta no cumple la restricción vegana.")
    if restrictions & {"dairy-free", "sin-lacteos", "sin-lácteos", "lactose-free", "sin-lactosa"} and has_any(dairy_terms):
        errors.append("La receta contiene lácteos.")
    if restrictions & {"gluten-free", "sin-gluten", "celiaco", "celíaco"} and has_any(gluten_terms):
        errors.append("La receta puede contener gluten.")
    for restriction in preferences.get("dietary_restrictions", []):
        restriction = " ".join(str(restriction).lower().split())
        if restriction and any(restriction in name for name in names):
            errors.append(f"La receta contiene el ingrediente restringido '{restriction}'.")
    for disliked in preferences.get("disliked_ingredients", []):
        disliked = " ".join(str(disliked).lower().split())
        if disliked and any(disliked in name for name in names):
            errors.append(f"La receta contiene el ingrediente no deseado '{disliked}'.")
    return errors
