from typing import Any, Optional
from apps.agent_core.llm_port import LLMPort, get_llm_port
from apps.agent_core.models import AgentRun, AgentRunType, AgentState
from apps.agent_core.tracer import WorkflowTracer
from apps.agent_core.notifications import notify_user
from apps.agent_core.state_machine import transition_run
from apps.agent_core.validators import validate_meal_plan
from apps.pantry.models import MealStatus, MealSuggestion, MealType, PantryItem


def _build_pantry_snapshot(
    user_id: str,
    ingredient_names: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    queryset = PantryItem.objects.filter(user_id=user_id, quantity__gt=0)
    if ingredient_names:
        normalized = [
            " ".join(name.strip().lower().split())
            for name in ingredient_names
            if name.strip()
        ]
        if normalized:
            queryset = queryset.filter(normalized_name__in=normalized)

    items = queryset.order_by("expires_at", "id")
    return [
        {
            "name": item.name,
            "quantity": float(item.quantity),
            "unit": item.unit,
            "expires_at": item.expires_at.isoformat() if item.expires_at else None,
        }
        for item in items
    ]


def execute_meal_plan_run(*, run_id: str, llm_port: Optional[LLMPort] = None) -> AgentRun:
    """
    Executes the autonomous Plan -> Verify -> Self-Correct loop for an existing AgentRun
    and notifies the user via ChannelCommunication upon completion.
    """
    port = llm_port or get_llm_port()
    run = AgentRun.objects.get(id=run_id)
    meal_type = run.trigger_context.get("meal_type", MealType.LUNCH)

    try:
        continuing_conversation = (
            run.run_type == AgentRunType.CONVERSATION
            and run.current_state == AgentState.PLANNING
        )
        input_metadata = {"stage": "meal_input", "meal_type": meal_type,
                          "ingredient_names": run.trigger_context.get("ingredient_names")}
        if continuing_conversation:
            WorkflowTracer.for_run(run).transition(
                to_state=run.current_state, reasoning_summary="Reading user pantry.",
                metadata=input_metadata,
            )
        else:
            transition_run(
                run, AgentState.PERCEIVING, reasoning_summary="Reading user pantry.",
                metadata=input_metadata,
            )
        pantry_snapshot = _build_pantry_snapshot(
            str(run.user_id),
            ingredient_names=run.trigger_context.get("ingredient_names"),
        )

        if not pantry_snapshot:
            run.final_output = {"reason": "Pantry is empty."}
            run.save(update_fields=["final_output", "updated_at"])
            WorkflowTracer.for_run(run).transition(
                to_state=AgentState.NEEDS_GROCERIES,
                reasoning_summary="Pantry is empty; cannot plan a meal.",
            )
            notify_user(
                user_id=run.user_id,
                related_run=run,
                content="Tu despensa está vacía. Agrega ingredientes para sugerirte una comida.",
            )
            return run

        if not continuing_conversation:
            transition_run(run, AgentState.PLANNING, reasoning_summary="Starting meal planning.")

        feedback_errors: Optional[list[str]] = None
        while run.attempt_count < run.max_attempts:
            run.attempt_count += 1
            run.save(update_fields=["attempt_count", "updated_at"])

            plan = port.generate_meal_plan(
                pantry_snapshot=pantry_snapshot,
                preferences={"meal_type": meal_type},
                feedback_errors=feedback_errors,
            )
            ingredients_dicts = [ing.model_dump() for ing in plan.ingredients]

            transition_run(
                run,
                AgentState.VERIFYING,
                reasoning_summary=f"Verifying plan attempt {run.attempt_count}.",
                metadata={"stage": "meal_validation", "title": plan.title,
                          "ingredients": ingredients_dicts},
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
                    metadata={"stage": "meal_persistence", "validation": "passed",
                              "suggestion_id": str(suggestion.id)},
                )
                notify_user(
                    user_id=run.user_id,
                    related_run=run,
                    related_meal=suggestion,
                    content=f"Sugerencia lista: {suggestion.title} ({suggestion.prep_time_minutes} min).",
                    metadata={
                        "suggestion_id": str(suggestion.id),
                        "meal_type": meal_type,
                        "source": run.trigger_context.get("source", "auto"),
                    },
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
                notify_user(
                    user_id=run.user_id,
                    related_run=run,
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
        notify_user(
            user_id=run.user_id,
            related_run=run,
            content=f"Ocurrió un error al planear tu comida: {exc}",
        )
        raise

    return run
