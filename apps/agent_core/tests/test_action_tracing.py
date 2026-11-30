from unittest.mock import patch

import pytest

from apps.agent_core.models import AgentRun, AgentRunType, AgentState
from apps.agent_core.tools import remove_or_consume_pantry_item_tool, suggest_meal_tool
from apps.agent_core.tracer import WorkflowTracer
from apps.pantry.models import User


@pytest.mark.django_db
def test_stock_action_reuses_conversation_run_without_completing_it():
    user = User.objects.create(email="trace@example.com", name="Chef", password="secret")
    tracer = WorkflowTracer.start(
        user=user, run_type=AgentRunType.CONVERSATION, initial_state=AgentState.PLANNING,
        trigger_context={"source": "telegram", "channel": "TELEGRAM"},
    )
    result = remove_or_consume_pantry_item_tool(user, "arroz", 1, "kg", tracer=tracer)
    assert result["skipped"][0]["reason"] == "not_in_pantry"
    assert AgentRun.objects.filter(user=user).count() == 1
    tracer.run.refresh_from_db()
    assert tracer.run.current_state == AgentState.PLANNING
    stages = list(tracer.run.transitions.values_list("metadata", flat=True))
    assert [entry["stage"] for entry in stages] == ["stock_validation", "stock_persistence"]


@pytest.mark.django_db
def test_failed_text_ingestion_preserves_private_failure_trace():
    from apps.pantry.services.pantry_service import add_pantry_items_from_text

    user = User.objects.create(email="failed-trace@example.com", name="Chef", password="secret")
    with patch("apps.pantry.services.pantry_service.get_llm_port") as port:
        port.return_value.extract_ticket_items.side_effect = RuntimeError("private exception")
        with pytest.raises(RuntimeError):
            add_pantry_items_from_text(user=user, text="private pantry text")
    run = AgentRun.objects.get(user=user)
    assert run.current_state == AgentState.FAILED
    assert run.trigger_context == {"source": "text", "raw_length": 19}
    assert run.error_reason == "Pantry text ingestion failed."
    assert run.transitions.get().metadata == {"stage": "operation_failure"}


@pytest.mark.django_db
def test_meal_action_delegates_using_existing_conversation_run():
    user = User.objects.create(email="meal-trace@example.com", name="Chef", password="secret")
    tracer = WorkflowTracer.start(
        user=user, run_type=AgentRunType.CONVERSATION, initial_state=AgentState.PLANNING,
        trigger_context={"source": "telegram", "channel": "TELEGRAM"},
    )
    with patch("apps.agent_core.meal_agent.execute_meal_plan_run", return_value=tracer.run) as execute:
        result = suggest_meal_tool(user, "DINNER", ["arroz"], tracer=tracer)
    execute.assert_called_once_with(run_id=str(tracer.run.id), llm_port=None)
    assert result.id == tracer.run.id
    assert AgentRun.objects.filter(user=user).count() == 1
    assert tracer.run.trigger_context["meal_type"] == "DINNER"
    assert tracer.run.trigger_context["source"] == "telegram"
    assert tracer.run.trigger_context["channel"] == "TELEGRAM"
    assert tracer.run.current_state == AgentState.PLANNING
