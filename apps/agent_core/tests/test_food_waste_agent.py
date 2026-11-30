from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from django.utils import timezone

from apps.agent_core.food_waste_agent import execute_food_waste_run
from apps.agent_core.llm_port import DeterministicMockLLMPort
from apps.agent_core.models import AgentRun, AgentRunType, AgentState
from apps.pantry.models import PantryCategory, PantryItem, User, UserPreference


@pytest.fixture
def user(db):
    return User.objects.create(email="waste@example.com", name="Waste Chef", password="secret")


def make_run(user):
    return AgentRun.objects.create(
        user=user, run_type=AgentRunType.FOOD_WASTE,
        max_attempts=6,
        trigger_context={"source": "test", "goal": "Usar lo que vence pronto"},
    )


def add_item(user, *, name="Calabacita", amount="2.00"):
    return PantryItem.objects.create(
        user=user, name=name, normalized_name=name.lower(), category=PantryCategory.PRODUCE,
        quantity=Decimal(amount), unit="pcs", expires_at=timezone.now() + timedelta(days=1),
    )


@pytest.mark.django_db
def test_autonomous_run_persists_pending_meal_without_deducting_stock(user):
    item = add_item(user)
    run = execute_food_waste_run(run_id=str(make_run(user).id), llm_port=DeterministicMockLLMPort())

    item.refresh_from_db()
    assert run.current_state == AgentState.COMMITTED
    assert run.final_output["inventory_deducted"] is False
    assert item.quantity == Decimal("2.00")
    assert run.meal_suggestions.get().status == "SUGGESTED"
    assert run.transitions.filter(metadata__selected_tools__isnull=False).exists()


@pytest.mark.django_db
def test_insufficient_inventory_finishes_without_pending_meal(user):
    run = execute_food_waste_run(run_id=str(make_run(user).id), llm_port=DeterministicMockLLMPort())
    assert run.current_state == AgentState.NEEDS_GROCERIES
    assert not run.meal_suggestions.exists()


@pytest.mark.django_db
def test_restricted_ingredient_never_becomes_pending_suggestion(user):
    add_item(user, name="Huevo")
    UserPreference.objects.create(user=user, dietary_restrictions=["huevo"])

    run = execute_food_waste_run(run_id=str(make_run(user).id), llm_port=DeterministicMockLLMPort())

    assert run.current_state == AgentState.NEEDS_GROCERIES
    assert not run.meal_suggestions.exists()
    assert run.final_output["errors"]


@pytest.mark.django_db
def test_tool_failure_is_recorded_and_raised_for_task_retry(user):
    class BrokenPort(DeterministicMockLLMPort):
        def decide_food_waste_action(self, **kwargs):
            raise RuntimeError("planner unavailable")

    run = make_run(user)
    with pytest.raises(RuntimeError, match="planner unavailable"):
        execute_food_waste_run(run_id=str(run.id), llm_port=BrokenPort())
    run.refresh_from_db()
    assert run.current_state == AgentState.FAILED
    assert "planner unavailable" in run.error_reason
    assert run.transitions.filter(to_state=AgentState.FAILED).exists()


@pytest.mark.django_db
def test_active_execution_lease_prevents_duplicate_worker(user):
    run = make_run(user)
    run.execution_token = uuid4()
    run.execution_lease_until = timezone.now() + timedelta(minutes=5)
    run.save(update_fields=["execution_token", "execution_lease_until"])

    result = execute_food_waste_run(
        run_id=str(run.id),
        llm_port=DeterministicMockLLMPort(),
    )

    assert result.current_state == AgentState.IDLE
    assert result.attempt_count == 0


@pytest.mark.django_db
def test_inventory_is_rechecked_after_recipe_proposal(user, monkeypatch):
    item = add_item(user)
    from apps.agent_core import food_waste_agent

    original_snapshot = food_waste_agent._pantry_snapshot
    calls = 0

    def change_stock_before_validation(target_user):
        nonlocal calls
        calls += 1
        if calls == 3:
            PantryItem.objects.filter(pk=item.pk).update(quantity=Decimal("0.00"))
        return original_snapshot(target_user)

    monkeypatch.setattr(food_waste_agent, "_pantry_snapshot", change_stock_before_validation)
    run = execute_food_waste_run(run_id=str(make_run(user).id), llm_port=DeterministicMockLLMPort())

    assert run.current_state == AgentState.NEEDS_GROCERIES
    assert not run.meal_suggestions.exists()
    assert run.transitions.filter(metadata__result__inventory_rechecked=True).exists()
