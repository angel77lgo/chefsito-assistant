"""Persistent, bounded autonomous runtime for scheduled daily meal planning."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from apps.agent_core.llm_port import LLMPort, MealPlanSchema, get_llm_port
from apps.agent_core.models import (
    AgentRun,
    AgentRunType,
    AgentState,
    AgentStateTransition,
)
from apps.agent_core.notifications import notify_user
from apps.agent_core.validators import validate_dietary_preferences, validate_meal_plan
from apps.pantry.models import (
    MealStatus,
    MealSuggestion,
    MealType,
    PantryItem,
    User,
    UserPreference,
)

MAX_ITERATIONS = 6
DEFAULT_TARGET_SUGGESTIONS = 3
ALLOWED_TOOLS = {
    "observe_pantry",
    "read_meal_history",
    "read_preferences",
    "read_today_meals",
    "propose_recipes",
    "validate_recipes",
    "save_suggestions",
    "notify_user",
}
MAX_TOOL_CALLS_PER_ITERATION = len(ALLOWED_TOOLS)
TERMINAL_STATES = {AgentState.COMMITTED, AgentState.NEEDS_GROCERIES, AgentState.FAILED}
VALID_SCHEDULED_MEAL_TYPES = {MealType.BREAKFAST, MealType.LUNCH, MealType.DINNER}


def _norm_title(title: str) -> str:
    return " ".join(title.strip().lower().split())


def _log(run: AgentRun, *, state: str, summary: str, metadata: dict[str, Any]) -> None:
    AgentStateTransition.objects.create(
        run=run,
        from_state=run.current_state,
        to_state=state,
        reasoning_summary=summary,
        metadata=metadata,
    )


def _pantry_snapshot(user: User) -> list[dict[str, Any]]:
    return [
        {
            "name": item.name,
            "quantity": float(item.quantity),
            "unit": item.unit,
            "expires_at": item.expires_at.isoformat(),
            "category": item.category,
        }
        for item in PantryItem.objects.filter(
            user=user,
            quantity__gt=0,
            expires_at__gte=timezone.now(),
        ).order_by("expires_at", "id")
    ]


def _preferences(user: User) -> dict[str, Any]:
    pref, _ = UserPreference.objects.get_or_create(user=user)
    return {
        "dietary_restrictions": pref.dietary_restrictions or [],
        "disliked_ingredients": pref.disliked_ingredients or [],
        "meal_times": pref.meal_times or {},
    }


def _today_meals_snapshot(user: User, meal_type: str, target_date: date) -> list[dict[str, Any]]:
    return [
        {
            "id": str(meal.id),
            "title": meal.title,
            "status": meal.status,
        }
        for meal in MealSuggestion.objects.filter(
            user=user,
            meal_type=meal_type,
            created_at__date=target_date,
        ).order_by("created_at", "id")
    ]


def enqueue_scheduled_meal_run(
    *,
    user: User,
    meal_type: str,
    scheduled_date: str | None = None,
    source: str = "scheduled",
    target_count: int = DEFAULT_TARGET_SUGGESTIONS,
) -> AgentRun | None:
    """Create at most one scheduled meal run per user, meal_type, and day."""
    if meal_type not in VALID_SCHEDULED_MEAL_TYPES:
        raise ValueError(f"Unsupported scheduled meal_type: {meal_type}")

    target_date = scheduled_date or timezone.localtime().date().isoformat()
    parsed_date = date.fromisoformat(target_date)
    now = timezone.now()

    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)

        active = (
            AgentRun.objects.filter(
                user=user,
                run_type=AgentRunType.MEAL_PLAN,
                trigger_context__source=source,
                trigger_context__meal_type=meal_type,
                trigger_context__scheduled_date=target_date,
                current_state__in=[
                    AgentState.IDLE,
                    AgentState.PERCEIVING,
                    AgentState.PLANNING,
                    AgentState.VERIFYING,
                    AgentState.REPLANNING,
                ],
            )
            .order_by("-created_at")
            .first()
        )
        if active:
            if active.execution_lease_until and active.execution_lease_until > now:
                return active
            if active.updated_at >= now - timedelta(minutes=15):
                return active
            previous = active.current_state
            active.current_state = AgentState.IDLE
            active.attempt_count = 0
            active.error_reason = "Recovered stale scheduled meal execution."
            active.save(update_fields=["current_state", "attempt_count", "error_reason", "updated_at"])
            AgentStateTransition.objects.create(
                run=active,
                from_state=previous,
                to_state=AgentState.IDLE,
                reasoning_summary="Recuperando ejecución programada que quedó sin actividad.",
                metadata={"recovered": True, "source": source, "meal_type": meal_type},
            )
            from apps.agent_core.tasks import run_scheduled_meal_task

            transaction.on_commit(lambda: run_scheduled_meal_task.delay(str(active.id)))
            return active

        already_completed = AgentRun.objects.filter(
            user=user,
            run_type=AgentRunType.MEAL_PLAN,
            trigger_context__source=source,
            trigger_context__meal_type=meal_type,
            trigger_context__scheduled_date=target_date,
            current_state__in=[AgentState.COMMITTED, AgentState.NEEDS_GROCERIES],
        ).exists()
        if already_completed:
            return None

        if MealSuggestion.objects.filter(
            user=user,
            meal_type=meal_type,
            created_at__date=parsed_date,
        ).exists():
            return None

        goal = f"Generar sugerencias autónomas para {meal_type} priorizando caducidad"
        run = AgentRun.objects.create(
            user=user,
            run_type=AgentRunType.MEAL_PLAN,
            max_attempts=MAX_ITERATIONS,
            trigger_context={
                "source": source,
                "meal_type": meal_type,
                "scheduled_date": target_date,
                "target_count": target_count,
                "goal": goal,
                "objective": goal,
            },
        )
        from apps.agent_core.tasks import run_scheduled_meal_task

        transaction.on_commit(lambda: run_scheduled_meal_task.delay(str(run.id)))
    return run


def execute_scheduled_meal_run(
    *,
    run_id: str,
    llm_port: LLMPort | None = None,
) -> AgentRun:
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
    meal_type = run.trigger_context.get("meal_type", MealType.LUNCH)
    scheduled_date_str = run.trigger_context.get("scheduled_date") or timezone.localtime().date().isoformat()
    target_date = date.fromisoformat(scheduled_date_str)
    target_count = int(run.trigger_context.get("target_count", DEFAULT_TARGET_SUGGESTIONS))
    objective = run.trigger_context.get(
        "goal",
        f"Generar sugerencias autónomas para {meal_type} priorizando caducidad",
    )

    observations: dict[str, Any] = {}
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    proposed_recipes: list[MealPlanSchema] = []
    valid_recipes: list[MealPlanSchema] = []
    validation_passed = False

    try:
        if run.current_state in TERMINAL_STATES:
            return run
        _log(
            run,
            state=AgentState.PERCEIVING,
            summary=f"Iniciando percepción para {meal_type}.",
            metadata={"meal_type": meal_type, "scheduled_date": scheduled_date_str},
        )
        run.current_state = AgentState.PERCEIVING
        run.save(update_fields=["current_state", "updated_at"])

        for iteration in range(min(MAX_ITERATIONS, run.max_attempts)):
            run.attempt_count = iteration + 1
            run.save(update_fields=["attempt_count", "updated_at"])

            if not observations:
                observations["pantry"] = _pantry_snapshot(user)
                observations["today_meals"] = _today_meals_snapshot(user, meal_type, target_date)

            decision = port.decide_scheduled_meal_action(
                meal_type=meal_type,
                objective=objective,
                observations=observations,
                prior_results=results,
                errors=errors,
                target_count=target_count,
            )
            objective = decision.objective
            _log(
                run,
                state=AgentState.PLANNING,
                summary=decision.decision_summary or "Decisión del agente planificador.",
                metadata={
                    "iteration": iteration + 1,
                    "objective": objective,
                    "meal_type": meal_type,
                    "selected_tools": decision.tools,
                },
            )
            run.current_state = AgentState.PLANNING
            run.save(update_fields=["current_state", "updated_at"])

            if decision.finish or not decision.tools:
                if observations.get("today_meals"):
                    run.final_output = {
                        "skipped": True,
                        "reason": decision.skip_reason or "Ya existen sugerencias vigentes para esta comida.",
                        "meal_type": meal_type,
                        "suggestion_ids": [],
                        "inventory_deducted": False,
                    }
                    _log(
                        run,
                        state=AgentState.COMMITTED,
                        summary="Ejecución omitida porque ya existen sugerencias hoy.",
                        metadata=run.final_output,
                    )
                    run.current_state = AgentState.COMMITTED
                    run.save(update_fields=["current_state", "final_output", "updated_at"])
                    return run

                run.final_output = {
                    "reason": decision.skip_reason or "No hay inventario utilizable o no se encontró una acción viable.",
                    "objective": objective,
                    "meal_type": meal_type,
                    "errors": errors,
                }
                _log(
                    run,
                    state=AgentState.NEEDS_GROCERIES,
                    summary="Ejecución finalizada sin sugerencias viables.",
                    metadata=run.final_output,
                )
                run.current_state = AgentState.NEEDS_GROCERIES
                run.save(update_fields=["current_state", "final_output", "updated_at"])
                notify_user(
                    user_id=user.id,
                    related_run=run,
                    channel="TELEGRAM" if user.telegram_chat_id else "WEB_PANEL",
                    content=f"No tienes suficientes ingredientes disponibles para planear tu {meal_type.lower()} de hoy.",
                    metadata={"meal_type": meal_type, "objective": objective},
                )
                return run

            selected = decision.tools[:MAX_TOOL_CALLS_PER_ITERATION]
            unknown = set(selected) - ALLOWED_TOOLS
            if unknown:
                errors = [f"Herramienta desconocida: {name}" for name in sorted(unknown)]
                _log(
                    run,
                    state=AgentState.REPLANNING,
                    summary="Herramienta no permitida seleccionada; replanteando.",
                    metadata={"errors": errors, "iteration": iteration + 1},
                )
                run.current_state = AgentState.REPLANNING
                run.save(update_fields=["current_state", "updated_at"])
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
                elif tool == "read_today_meals":
                    observations["today_meals"] = _today_meals_snapshot(user, meal_type, target_date)
                    result = {"count": len(observations["today_meals"]), "meals": observations["today_meals"]}
                elif tool == "propose_recipes":
                    if not {"meal_history", "preferences"}.issubset(observations):
                        proposed_recipes = []
                        result = {
                            "recipes": [],
                            "deferred": True,
                            "reason": "Falta consultar historial y preferencias antes de proponer.",
                        }
                        item = {"tool": tool, "result": result}
                        results.append(item)
                        _log(
                            run,
                            state=AgentState.VERIFYING,
                            summary="Propuesta diferida hasta observar historial y preferencias.",
                            metadata=item,
                        )
                        continue
                    proposed_recipes = decision.recipes[:target_count]
                    result = {"count": len(proposed_recipes), "titles": [r.title for r in proposed_recipes]}
                    if not proposed_recipes:
                        errors = ["El agente seleccionó propose_recipes sin recetas estructuradas."]
                elif tool == "validate_recipes":
                    if not proposed_recipes:
                        errors = ["No existen recetas propuestas que validar."]
                        validation_passed = False
                        valid_recipes = []
                        result = {"valid": False, "valid_count": 0, "errors": errors}
                    else:
                        live_pantry = _pantry_snapshot(user)
                        prefs = observations.get("preferences", _preferences(user))
                        existing_titles = {
                            _norm_title(m["title"])
                            for m in observations.get("today_meals", [])
                        }
                        seen_titles: set[str] = set()
                        candidate_errors: list[str] = []
                        candidate_valid: list[MealPlanSchema] = []
                        for recipe in proposed_recipes:
                            norm_t = _norm_title(recipe.title)
                            if norm_t in seen_titles or norm_t in existing_titles:
                                candidate_errors.append(f"Título duplicado para hoy: '{recipe.title}'.")
                                continue
                            seen_titles.add(norm_t)
                            ing_dicts = [i.model_dump() for i in recipe.ingredients]
                            stock_check = validate_meal_plan(
                                ingredients=ing_dicts,
                                pantry_snapshot=live_pantry,
                            )
                            diet_errors = validate_dietary_preferences(
                                ing_dicts,
                                prefs,
                                live_pantry,
                            )
                            recipe_errors = stock_check.errors + diet_errors
                            if recipe_errors:
                                candidate_errors.extend(recipe_errors)
                            else:
                                candidate_valid.append(recipe)
                        valid_recipes = candidate_valid
                        errors = candidate_errors
                        validation_passed = bool(valid_recipes) and not errors
                        result = {
                            "valid": validation_passed,
                            "valid_count": len(valid_recipes),
                            "errors": errors,
                            "inventory_rechecked": True,
                        }
                elif tool == "save_suggestions":
                    if not valid_recipes or not validation_passed:
                        result = {"saved": False, "reason": "Las recetas no superaron la validación determinista."}
                        if not errors:
                            errors = [result["reason"]]
                    else:
                        with transaction.atomic():
                            existing = list(MealSuggestion.objects.filter(run=run).order_by("created_at", "id"))
                            if not existing:
                                existing = [
                                    MealSuggestion.objects.create(
                                        user=user,
                                        run=run,
                                        meal_type=meal_type,
                                        title=recipe.title[:200],
                                        ingredients=[i.model_dump() for i in recipe.ingredients],
                                        instructions=recipe.instructions,
                                        prep_time_minutes=recipe.prep_time_minutes,
                                        status=MealStatus.SUGGESTED,
                                    )
                                    for recipe in valid_recipes
                                ]
                        item = {
                            "tool": tool,
                            "result": {
                                "saved": True,
                                "suggestion_ids": [str(s.id) for s in existing],
                            },
                        }
                        results.append(item)
                        _log(
                            run,
                            state=AgentState.VERIFYING,
                            summary=f"{len(existing)} sugerencia(s) persistida(s) sin descontar inventario.",
                            metadata=item,
                        )
                        continue
                elif tool == "notify_user":
                    suggestions = list(MealSuggestion.objects.filter(run=run).order_by("created_at", "id"))
                    if not suggestions:
                        result = {"sent": False, "reason": "No hay sugerencias persistidas."}
                    else:
                        titles = ", ".join(s.title for s in suggestions)
                        linked = bool(user.telegram_chat_id)
                        communication = notify_user(
                            user_id=user.id,
                            related_run=run,
                            related_meal=suggestions[0],
                            channel="TELEGRAM" if linked else "WEB_PANEL",
                            content=(
                                f"Sugerencias listas para tu {meal_type.lower()}: {titles}. "
                                "Confirma cuando cocines alguna; no hemos descontado ingredientes."
                            ),
                            metadata={
                                "objective": objective,
                                "meal_type": meal_type,
                                "suggestion_ids": [str(s.id) for s in suggestions],
                            },
                        )
                        result = {
                            "sent": communication.delivery_status != "FAILED",
                            "channel": communication.channel,
                            "communication_id": str(communication.id),
                        }
                else:
                    continue

                item = {"tool": tool, "result": result}
                results.append(item)
                _log(
                    run,
                    state=AgentState.VERIFYING,
                    summary=f"Herramienta ejecutada: {tool}.",
                    metadata=item,
                )

            saved_suggestions = list(MealSuggestion.objects.filter(run=run).order_by("created_at", "id"))
            if saved_suggestions and validation_passed:
                run.final_output = {
                    "objective": objective,
                    "meal_type": meal_type,
                    "suggestion_ids": [str(s.id) for s in saved_suggestions],
                    "titles": [s.title for s in saved_suggestions],
                    "inventory_deducted": False,
                    "tools": results,
                }
                _log(
                    run,
                    state=AgentState.COMMITTED,
                    summary="Sugerencias verificadas; ejecución programada completada.",
                    metadata=run.final_output,
                )
                run.current_state = AgentState.COMMITTED
                run.save(update_fields=["current_state", "final_output", "updated_at"])
                return run

            if errors:
                _log(
                    run,
                    state=AgentState.REPLANNING,
                    summary="Validación fallida; el LLM replanteará las recetas.",
                    metadata={"errors": errors, "iteration": iteration + 1},
                )
                run.current_state = AgentState.REPLANNING
                run.save(update_fields=["current_state", "updated_at"])

        run.final_output = {
            "objective": objective,
            "meal_type": meal_type,
            "reason": "Se alcanzó el límite de iteraciones.",
            "errors": errors,
            "tools": results,
        }
        _log(
            run,
            state=AgentState.NEEDS_GROCERIES,
            summary="Límite de iteraciones alcanzado.",
            metadata=run.final_output,
        )
        run.current_state = AgentState.NEEDS_GROCERIES
        run.save(update_fields=["current_state", "final_output", "updated_at"])
        return run

    except Exception as exc:
        run.refresh_from_db()
        run.error_reason = str(exc)
        run.final_output = {
            "objective": objective,
            "meal_type": meal_type,
            "tools": results,
            "errors": errors,
            "retryable": True,
        }
        _log(
            run,
            state=AgentState.FAILED,
            summary="Error en ejecución programada autónoma.",
            metadata={"error": str(exc), "retryable": True},
        )
        run.current_state = AgentState.FAILED
        run.save(update_fields=["error_reason", "current_state", "final_output", "updated_at"])
        raise
    finally:
        AgentRun.objects.filter(pk=run_id, execution_token=token).update(
            execution_token=None,
            execution_lease_until=None,
            updated_at=timezone.now(),
        )
