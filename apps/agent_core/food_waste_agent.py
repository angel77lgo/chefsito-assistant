"""Persistent, bounded autonomous runtime for preventing pantry waste."""
from __future__ import annotations

from datetime import timedelta
import hashlib
import json
from uuid import uuid4
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.agent_core.llm_port import LLMPort, get_llm_port
from apps.agent_core.models import (
    AgentRun, AgentRunType, AgentState, AgentStateTransition,
)
from apps.agent_core.notifications import notify_user
from apps.agent_core.validators import validate_meal_plan
from apps.pantry.models import (
    MealStatus, MealSuggestion, MealType, PantryItem, User, UserPreference,
)

MAX_ITERATIONS = 6
MAX_TOOL_CALLS_PER_ITERATION = len({
    "observe_pantry", "read_meal_history", "read_preferences",
    "propose_recipe", "validate_recipe", "save_suggestion", "notify_user",
})
ALLOWED_TOOLS = {
    "observe_pantry", "read_meal_history", "read_preferences",
    "propose_recipe", "validate_recipe", "save_suggestion", "notify_user",
}
TERMINAL_STATES = {AgentState.COMMITTED, AgentState.NEEDS_GROCERIES, AgentState.FAILED}


def enqueue_food_waste_run(*, user: User, source: str) -> AgentRun | None:
    """Create at most one active run per user and dispatch only after commit."""
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        active = AgentRun.objects.filter(
            user=user, run_type=AgentRunType.FOOD_WASTE,
            current_state__in=[AgentState.IDLE, AgentState.PERCEIVING, AgentState.PLANNING,
                               AgentState.VERIFYING, AgentState.REPLANNING],
        ).order_by("-created_at").first()
        if active:
            if active.execution_lease_until and active.execution_lease_until > timezone.now():
                return active
            if active.updated_at >= timezone.now() - timedelta(minutes=15):
                return active
            previous = active.current_state
            active.current_state = AgentState.IDLE
            active.attempt_count = 0
            active.error_reason = "Recovered stale autonomous execution."
            active.save(update_fields=["current_state", "attempt_count", "error_reason", "updated_at"])
            AgentStateTransition.objects.create(
                run=active, from_state=previous, to_state=AgentState.IDLE,
                reasoning_summary="Recuperando ejecución que quedó sin actividad.",
                metadata={"recovered": True, "source": source},
            )
            from apps.agent_core.tasks import run_food_waste_task
            transaction.on_commit(lambda: run_food_waste_task.delay(str(active.id)))
            return active
        fingerprint = _inventory_fingerprint(user)
        recent = AgentRun.objects.filter(
            user=user, run_type=AgentRunType.FOOD_WASTE,
            created_at__gte=timezone.now() - timedelta(hours=24),
        ).order_by("-created_at").first()
        if (recent and recent.current_state != AgentState.FAILED
                and source == "scheduled" and recent.trigger_context.get("source") == "scheduled"):
            return None
        if recent and recent.trigger_context.get("pantry_fingerprint") == fingerprint:
            if recent.current_state != AgentState.FAILED:
                return None
            if int(recent.trigger_context.get("task_retries", 0)) >= 2:
                return None
            recent.current_state = AgentState.IDLE
            recent.attempt_count = 0
            recent.error_reason = None
            recent.save(update_fields=["current_state", "attempt_count", "error_reason", "updated_at"])
            from apps.agent_core.tasks import run_food_waste_task
            transaction.on_commit(lambda: run_food_waste_task.delay(str(recent.id)))
            return recent
        run = AgentRun.objects.create(
            user=user, run_type=AgentRunType.FOOD_WASTE, max_attempts=MAX_ITERATIONS,
            trigger_context={"source": source, "goal": "Aprovechar ingredientes próximos a caducar",
                             "objective": "Aprovechar ingredientes próximos a caducar",
                             "pantry_fingerprint": fingerprint},
        )
        from apps.agent_core.tasks import run_food_waste_task
        transaction.on_commit(lambda: run_food_waste_task.delay(str(run.id)))
    return run


def _inventory_fingerprint(user: User) -> str:
    payload = list(PantryItem.objects.filter(user=user).order_by("id").values_list(
        "id", "quantity", "unit", "expires_at", "updated_at",
    ))
    stable = json.dumps(
        [[str(value) for value in row] for row in payload], separators=(",", ":"),
    )
    return hashlib.sha256(stable.encode("utf-8")).hexdigest()


def _log(run: AgentRun, *, state: str, summary: str, metadata: dict[str, Any]) -> None:
    AgentStateTransition.objects.create(
        run=run, from_state=run.current_state, to_state=state,
        reasoning_summary=summary, metadata=metadata,
    )


def _pantry_snapshot(user: User) -> list[dict[str, Any]]:
    return [{
        "name": item.name, "quantity": float(item.quantity), "unit": item.unit,
        "expires_at": item.expires_at.isoformat(), "category": item.category,
    } for item in PantryItem.objects.filter(
        user=user, quantity__gt=0, expires_at__gte=timezone.now(),
    )
        .order_by("expires_at", "id")]


def _preferences(user: User) -> dict[str, Any]:
    pref, _ = UserPreference.objects.get_or_create(user=user)
    return {
        "dietary_restrictions": pref.dietary_restrictions or [],
        "disliked_ingredients": pref.disliked_ingredients or [],
    }


def _deterministic_diet_check(
    ingredients: list[dict[str, Any]],
    preferences: dict[str, Any],
    pantry_snapshot: list[dict[str, Any]] | None = None,
) -> list[str]:
    names = [" ".join(str(i.get("name", "")).lower().split()) for i in ingredients]
    errors = []
    restrictions = {"-".join(str(r).lower().replace("_", " ").split())
                    for r in preferences.get("dietary_restrictions", [])}
    def has_any(terms: tuple[str, ...]) -> bool:
        return any(term in name for term in terms for name in names)

    meat_terms = ("pollo", "pavo", "res", "cerdo", "carne", "pescado", "fish", "meat",
                  "marisco", "camarón", "atun", "atún", "jamón", "salchicha")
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


def execute_food_waste_run(*, run_id: str, llm_port: LLMPort | None = None) -> AgentRun:
    """LLM chooses tool calls; deterministic runtime executes and validates each."""
    now = timezone.now()
    token = uuid4()
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run_id)
        if run.current_state in TERMINAL_STATES:
            return run
        if run.execution_lease_until and run.execution_lease_until > now:
            return run
        run.execution_token = token
        run.execution_lease_until = now + timedelta(minutes=30)
        run.save(update_fields=["execution_token", "execution_lease_until", "updated_at"])
    user = run.user
    port = llm_port or get_llm_port()
    observations: dict[str, Any] = {}
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    recipe = None
    validation_passed = False
    objective = run.trigger_context.get("goal", "Aprovechar ingredientes próximos a caducar")

    try:
        if run.current_state in TERMINAL_STATES:
            return run
        run.current_state = AgentState.PERCEIVING
        run.save(update_fields=["current_state", "updated_at"])

        for iteration in range(min(MAX_ITERATIONS, run.max_attempts)):
            run.attempt_count = iteration + 1
            run.save(update_fields=["attempt_count", "updated_at"])
            if not observations:
                observations["pantry"] = _pantry_snapshot(user)
                prioritized = [item for item in observations["pantry"] if item["expires_at"]]
                objective = (
                    "Usar primero ingredientes que vencen antes de " +
                    (prioritized[0]["expires_at"] if prioritized else "evitar desperdicio")
                )
                run.trigger_context = {**run.trigger_context, "goal": objective, "objective": objective}
                run.save(update_fields=["trigger_context", "updated_at"])
            decision = port.decide_food_waste_action(
                objective=objective, observations=observations,
                prior_results=results, errors=errors,
            )
            objective = decision.objective
            run.current_state = AgentState.PLANNING
            run.save(update_fields=["current_state", "updated_at"])
            _log(run, state=AgentState.PLANNING, summary=decision.decision_summary or "Decisión del agente.",
                 metadata={"iteration": iteration + 1, "objective": objective, "selected_tools": decision.tools})

            if not decision.tools or decision.finish:
                final_state = AgentState.NEEDS_GROCERIES if not observations.get("pantry") else AgentState.NEEDS_GROCERIES
                run.current_state = final_state
                run.final_output = {"reason": "No hay inventario utilizable o el agente no encontró una acción viable.", "objective": objective}
                run.save(update_fields=["current_state", "final_output", "updated_at"])
                _log(run, state=final_state, summary="Ejecución finalizada sin receta pendiente.", metadata=run.final_output)
                return run

            # Reject unknown tools; repeat tools are bounded and each has a typed result.
            selected = decision.tools[:MAX_TOOL_CALLS_PER_ITERATION]
            unknown = set(selected) - ALLOWED_TOOLS
            if unknown:
                errors = [f"Herramienta desconocida: {name}" for name in sorted(unknown)]
                continue
            for tool in selected:
                result: dict[str, Any]
                if tool == "observe_pantry":
                    observations["pantry"] = _pantry_snapshot(user)
                    result = {"item_count": len(observations["pantry"]), "items": observations["pantry"]}
                elif tool == "read_meal_history":
                    from apps.pantry.services.meal_service import list_user_meal_history
                    observations["meal_history"] = list_user_meal_history(user=user, limit=10)
                    result = {"meals": observations["meal_history"]}
                elif tool == "read_preferences":
                    observations["preferences"] = _preferences(user)
                    result = observations["preferences"]
                elif tool == "propose_recipe":
                    if not {"meal_history", "preferences"}.issubset(observations):
                        recipe = None
                        result = {"recipe": None, "deferred": True,
                                  "reason": "Falta consultar historial y restricciones antes de proponer."}
                        results.append({"tool": tool, "result": result})
                        _log(run, state=AgentState.VERIFYING, summary="Propuesta diferida hasta observar historial y preferencias.",
                             metadata=results[-1])
                        continue
                    recipe = decision.recipe
                    result = {"recipe": recipe.model_dump() if recipe else None}
                    if not recipe:
                        errors = ["El agente seleccionó propose_recipe sin receta estructurada."]
                elif tool == "validate_recipe":
                    if recipe is None:
                        errors = ["No existe receta que validar."]
                        result = {"valid": False, "errors": errors}
                    else:
                        # Re-read live stock at validation time; recipe is never deducted here.
                        live_pantry = _pantry_snapshot(user)
                        stock_check = validate_meal_plan(
                            ingredients=[i.model_dump() for i in recipe.ingredients],
                            pantry_snapshot=live_pantry,
                        )
                        diet_errors = _deterministic_diet_check(
                            [i.model_dump() for i in recipe.ingredients],
                            observations.get("preferences", _preferences(user)),
                            live_pantry,
                        )
                        errors = stock_check.errors + diet_errors
                        validation_passed = stock_check.is_valid and not diet_errors
                        result = {"valid": validation_passed, "errors": errors, "inventory_rechecked": True}
                elif tool == "save_suggestion":
                    if recipe is None or not validation_passed:
                        result = {"saved": False, "reason": "La receta no superó la validación determinista."}
                        errors = [result["reason"]]
                    else:
                        with transaction.atomic():
                            suggestion = MealSuggestion.objects.filter(run=run).first()
                            if suggestion is None:
                                suggestion = MealSuggestion.objects.create(
                                    user=user, run=run, meal_type=MealType.LUNCH,
                                    title=recipe.title, ingredients=[i.model_dump() for i in recipe.ingredients],
                                    instructions=recipe.instructions, prep_time_minutes=recipe.prep_time_minutes,
                                    status=MealStatus.SUGGESTED,
                                )
                        results.append({"tool": tool, "result": {"saved": True, "suggestion_id": str(suggestion.id)}})
                        _log(run, state=AgentState.VERIFYING, summary="Receta pendiente persistida sin descontar inventario.",
                             metadata=results[-1])
                        continue
                elif tool == "notify_user":
                    suggestion = MealSuggestion.objects.filter(run=run).first()
                    if suggestion is None:
                        result = {"sent": False, "reason": "No hay comida pendiente persistida."}
                    else:
                        linked = bool(user.telegram_chat_id)
                        communication = notify_user(
                            user_id=user.id, related_run=run, related_meal=suggestion,
                            channel="TELEGRAM" if linked else "WEB_PANEL",
                            content=f"Sugerencia para aprovechar tu despensa: {suggestion.title}. Confirma cuando la prepares; no hemos descontado ingredientes.",
                            metadata={"objective": objective, "suggestion_id": str(suggestion.id)},
                        )
                        result = {"sent": communication.delivery_status != "FAILED", "channel": communication.channel,
                                  "communication_id": str(communication.id)}
                else:
                    continue
                item = {"tool": tool, "result": result}
                results.append(item)
                _log(run, state=AgentState.VERIFYING, summary=f"Herramienta ejecutada: {tool}.", metadata=item)

            suggestion = MealSuggestion.objects.filter(run=run).first()
            if suggestion and validation_passed:
                run.final_output = {"objective": objective, "suggestion_id": str(suggestion.id),
                                    "title": suggestion.title, "tools": results,
                                    "inventory_deducted": False}
                run.current_state = AgentState.COMMITTED
                run.save(update_fields=["current_state", "final_output", "updated_at"])
                _log(run, state=AgentState.COMMITTED, summary="Sugerencia verificada; ejecución completada.",
                     metadata=run.final_output)
                return run
            if errors:
                run.current_state = AgentState.REPLANNING
                run.save(update_fields=["current_state", "updated_at"])
                _log(run, state=AgentState.REPLANNING, summary="Validación fallida; el LLM replanteará la acción.",
                     metadata={"errors": errors, "iteration": iteration + 1})
        run.current_state = AgentState.NEEDS_GROCERIES
        run.final_output = {"objective": objective, "reason": "Se alcanzó el límite de iteraciones.",
                            "errors": errors, "tools": results}
        run.save(update_fields=["current_state", "final_output", "updated_at"])
        _log(run, state=AgentState.NEEDS_GROCERIES, summary="Límite de iteraciones alcanzado.", metadata=run.final_output)
        return run
    except Exception as exc:
        run.refresh_from_db()
        run.error_reason = str(exc)
        run.current_state = AgentState.FAILED
        run.final_output = {"objective": objective, "tools": results, "errors": errors, "retryable": True}
        run.save(update_fields=["error_reason", "current_state", "final_output", "updated_at"])
        _log(run, state=AgentState.FAILED, summary="Error en ejecución autónoma.", metadata={"error": str(exc), "retryable": True})
        raise
    finally:
        AgentRun.objects.filter(pk=run_id, execution_token=token).update(
            execution_token=None, execution_lease_until=None, updated_at=timezone.now(),
        )
