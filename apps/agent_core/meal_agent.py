from typing import Any, Optional
from apps.agent_core.llm_port import LLMPort, get_llm_port
from apps.agent_core.models import (
    AgentRun,
    AgentState,
    ChannelCommunication,
    CommunicationChannel,
    CommunicationDirection,
    DeliveryStatus,
)
from apps.agent_core.state_machine import transition_run
from apps.agent_core.validators import validate_meal_plan
from apps.pantry.models import MealStatus, MealSuggestion, MealType, PantryItem


def _build_pantry_snapshot(user_id: str) -> list[dict[str, Any]]:
    items = PantryItem.objects.filter(user_id=user_id, quantity__gt=0).order_by("expires_at", "id")
    return [
        {
            "name": item.name,
            "quantity": float(item.quantity),
            "unit": item.unit,
            "expires_at": item.expires_at.isoformat() if item.expires_at else None,
        }
        for item in items
    ]


def _notify_user(
    *,
    run: AgentRun,
    content: str,
    related_meal: Optional[MealSuggestion] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> ChannelCommunication:
    return ChannelCommunication.objects.create(
        user_id=run.user_id,
        channel=CommunicationChannel.WEB_PANEL,
        direction=CommunicationDirection.OUTBOUND_PROACTIVE,
        delivery_status=DeliveryStatus.DELIVERED,
        content=content,
        related_run=run,
        related_meal=related_meal,
        metadata=metadata or {},
    )


def execute_meal_plan_run(*, run_id: str, llm_port: Optional[LLMPort] = None) -> AgentRun:
    """
    Executes the autonomous Plan -> Verify -> Self-Correct loop for an existing AgentRun
    and notifies the user via ChannelCommunication upon completion.
    """
    port = llm_port or get_llm_port()
    run = AgentRun.objects.get(id=run_id)
    meal_type = run.trigger_context.get("meal_type", MealType.LUNCH)

    try:
        transition_run(run, AgentState.PERCEIVING, reasoning_summary="Reading user pantry.")
        pantry_snapshot = _build_pantry_snapshot(str(run.user_id))

        if not pantry_snapshot:
            run.final_output = {"reason": "Pantry is empty."}
            run.save(update_fields=["final_output", "updated_at"])
            transition_run(
                run,
                AgentState.NEEDS_GROCERIES,
                reasoning_summary="Pantry is empty; cannot plan a meal.",
            )
            _notify_user(
                run=run,
                content="Tu despensa está vacía. Agrega ingredientes para sugerirte una comida.",
            )
            return run

        transition_run(run, AgentState.PLANNING, reasoning_summary="Starting meal planning.")

        feedback_errors: Optional[list[str]] = None
        while run.attempt_count < run.max_attempts:
            run.attempt_count += 1
            run.save(update_fields=["attempt_count", "updated_at"])

            plan = port.generate_meal_plan(
                pantry_snapshot=pantry_snapshot,
                feedback_errors=feedback_errors,
            )
            ingredients_dicts = [ing.model_dump() for ing in plan.ingredients]

            transition_run(
                run,
                AgentState.VERIFYING,
                reasoning_summary=f"Verifying plan attempt {run.attempt_count}.",
                metadata={"title": plan.title, "ingredients": ingredients_dicts},
            )

            validation = validate_meal_plan(
                ingredients=ingredients_dicts,
                pantry_snapshot=pantry_snapshot,
            )

            if validation.is_valid:
                suggestion = MealSuggestion.objects.create(
                    user_id=run.user_id,
                    run=run,
                    meal_type=meal_type,
                    title=plan.title,
                    ingredients=ingredients_dicts,
                    instructions=plan.instructions,
                    prep_time_minutes=plan.prep_time_minutes,
                    status=MealStatus.SUGGESTED,
                )
                run.final_output = {
                    "suggestion_id": str(suggestion.id),
                    "title": suggestion.title,
                    "ingredients": suggestion.ingredients,
                }
                run.save(update_fields=["final_output", "updated_at"])
                transition_run(
                    run,
                    AgentState.COMMITTED,
                    reasoning_summary="Meal plan verified and committed.",
                    metadata={"suggestion_id": str(suggestion.id)},
                )
                _notify_user(
                    run=run,
                    related_meal=suggestion,
                    content=f"Sugerencia lista: {suggestion.title} ({suggestion.prep_time_minutes} min).",
                )
                return run

            feedback_errors = validation.errors
            if run.attempt_count < run.max_attempts:
                transition_run(
                    run,
                    AgentState.REPLANNING,
                    reasoning_summary="Validation failed; self-correcting.",
                    metadata={"errors": validation.errors},
                )
                transition_run(
                    run,
                    AgentState.PLANNING,
                    reasoning_summary=f"Retrying planning (attempt {run.attempt_count + 1}).",
                )
            else:
                run.final_output = {
                    "errors": validation.errors,
                    "missing_ingredients": validation.missing_ingredients,
                }
                run.save(update_fields=["final_output", "updated_at"])
                transition_run(
                    run,
                    AgentState.NEEDS_GROCERIES,
                    reasoning_summary="Max attempts reached without valid plan.",
                    metadata=run.final_output,
                )
                _notify_user(
                    run=run,
                    content="No hay stock suficiente para armar una receta válida. Revisa los faltantes.",
                    metadata=run.final_output,
                )
                return run

    except Exception as exc:
        run.error_reason = str(exc)
        run.save(update_fields=["error_reason", "updated_at"])
        if run.current_state not in (
            AgentState.COMMITTED,
            AgentState.NEEDS_GROCERIES,
            AgentState.FAILED,
        ):
            transition_run(run, AgentState.FAILED, reasoning_summary=f"Unhandled error: {exc}")
        _notify_user(
            run=run,
            content=f"Ocurrió un error al planear tu comida: {exc}",
        )
        raise

    return run
