from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from django.utils import timezone

from apps.agent_core.llm_port import DeterministicMockLLMPort
from apps.agent_core.models import (
    AgentRun,
    AgentRunType,
    AgentState,
    ChannelCommunication,
    CommunicationChannel,
)
from apps.agent_core.scheduled_meal_agent import execute_scheduled_meal_run
from apps.pantry.models import MealType, PantryCategory, PantryItem, User, UserPreference
from apps.pantry.tasks import generate_scheduled_meal_suggestions


@pytest.fixture
def user(db):
    return User.objects.create(
        email="scheduled@example.com",
        name="Scheduled Chef",
        password="secret",
    )


def make_run(user, *, meal_type=MealType.LUNCH, scheduled_date=None):
    target_date = scheduled_date or timezone.localtime().date().isoformat()
    return AgentRun.objects.create(
        user=user,
        run_type=AgentRunType.MEAL_PLAN,
        max_attempts=6,
        trigger_context={
            "source": "scheduled",
            "meal_type": meal_type,
            "scheduled_date": target_date,
            "target_count": 3,
            "goal": f"Generar sugerencias autónomas para {meal_type}",
        },
    )


def add_item(user, *, name="Calabacita", amount="2.00", days=1):
    return PantryItem.objects.create(
        user=user,
        name=name,
        normalized_name=name.lower(),
        category=PantryCategory.PRODUCE,
        quantity=Decimal(amount),
        unit="pcs",
        expires_at=timezone.now() + timedelta(days=days),
    )


@pytest.mark.django_db
def test_scheduled_meal_run_generates_validated_suggestions_and_notifies(user):
    item1 = add_item(user, name="Calabacita", days=1)
    item2 = add_item(user, name="Jitomate", days=2)

    run = execute_scheduled_meal_run(
        run_id=str(make_run(user).id),
        llm_port=DeterministicMockLLMPort(),
    )

    item1.refresh_from_db()
    item2.refresh_from_db()
    assert run.current_state == AgentState.COMMITTED
    assert run.final_output["inventory_deducted"] is False
    assert item1.quantity == Decimal("2.00")
    assert item2.quantity == Decimal("2.00")

    suggestions = list(run.meal_suggestions.all())
    assert len(suggestions) == 3
    assert all(s.status == "SUGGESTED" for s in suggestions)
    assert len({s.title for s in suggestions}) == 3
    assert run.transitions.filter(metadata__selected_tools__isnull=False).exists()

    comm = ChannelCommunication.objects.filter(user=user, related_run=run).first()
    assert comm is not None
    assert comm.channel == CommunicationChannel.WEB_PANEL


@pytest.mark.django_db
def test_scheduled_meal_run_notifies_telegram_when_linked(user, monkeypatch):
    user.telegram_chat_id = "999888777"
    user.save(update_fields=["telegram_chat_id"])
    add_item(user, name="Espinaca", days=1)

    sent_messages = []

    def fake_send(content, *, chat_id=None, parse_mode=None):
        sent_messages.append({"content": content, "chat_id": chat_id})
        return {"ok": True, "message_id": 42}

    monkeypatch.setattr("apps.agent_core.notifications.send_telegram_message", fake_send)

    run = execute_scheduled_meal_run(
        run_id=str(make_run(user, meal_type=MealType.BREAKFAST).id),
        llm_port=DeterministicMockLLMPort(),
    )

    assert run.current_state == AgentState.COMMITTED
    assert len(sent_messages) == 1
    assert sent_messages[0]["chat_id"] == "999888777"
    comm = ChannelCommunication.objects.get(user=user, related_run=run)
    assert comm.channel == CommunicationChannel.TELEGRAM


@pytest.mark.django_db
def test_scheduled_meal_run_empty_pantry_needs_groceries(user):
    run = execute_scheduled_meal_run(
        run_id=str(make_run(user).id),
        llm_port=DeterministicMockLLMPort(),
    )

    assert run.current_state == AgentState.NEEDS_GROCERIES
    assert not run.meal_suggestions.exists()
    assert ChannelCommunication.objects.filter(user=user, related_run=run).exists()


@pytest.mark.django_db
def test_scheduled_meal_run_blocks_restricted_ingredients_and_replans(user):
    add_item(user, name="Huevo")
    UserPreference.objects.create(user=user, dietary_restrictions=["huevo"])

    run = execute_scheduled_meal_run(
        run_id=str(make_run(user).id),
        llm_port=DeterministicMockLLMPort(),
    )

    assert run.current_state == AgentState.NEEDS_GROCERIES
    assert not run.meal_suggestions.exists()
    assert run.final_output["errors"]
    assert run.transitions.filter(to_state=AgentState.REPLANNING).exists()


@pytest.mark.django_db
def test_scheduled_meal_run_rechecks_live_inventory_before_saving(user, monkeypatch):
    item = add_item(user, name="Calabacita")
    from apps.agent_core import scheduled_meal_agent

    original_snapshot = scheduled_meal_agent._pantry_snapshot
    calls = 0

    def zero_stock_before_validation(target_user):
        nonlocal calls
        calls += 1
        if calls == 3:
            PantryItem.objects.filter(pk=item.pk).update(quantity=Decimal("0.00"))
        return original_snapshot(target_user)

    monkeypatch.setattr(scheduled_meal_agent, "_pantry_snapshot", zero_stock_before_validation)

    run = execute_scheduled_meal_run(
        run_id=str(make_run(user).id),
        llm_port=DeterministicMockLLMPort(),
    )

    assert run.current_state == AgentState.NEEDS_GROCERIES
    assert not run.meal_suggestions.exists()
    assert run.transitions.filter(metadata__result__inventory_rechecked=True).exists()


@pytest.mark.django_db
def test_scheduled_meal_run_active_lease_prevents_duplicate_execution(user):
    run = make_run(user)
    run.execution_token = uuid4()
    run.execution_lease_until = timezone.now() + timedelta(minutes=5)
    run.save(update_fields=["execution_token", "execution_lease_until"])

    result = execute_scheduled_meal_run(
        run_id=str(run.id),
        llm_port=DeterministicMockLLMPort(),
    )

    assert result.current_state == AgentState.IDLE
    assert result.attempt_count == 0


@pytest.mark.django_db
def test_scheduled_meal_run_failure_records_failed_state_and_reraises(user):
    class BrokenPort(DeterministicMockLLMPort):
        def decide_scheduled_meal_action(self, **kwargs):
            raise RuntimeError("scheduled planner unavailable")

    run = make_run(user)
    with pytest.raises(RuntimeError, match="scheduled planner unavailable"):
        execute_scheduled_meal_run(run_id=str(run.id), llm_port=BrokenPort())

    run.refresh_from_db()
    assert run.current_state == AgentState.FAILED
    assert "scheduled planner unavailable" in run.error_reason
    assert run.transitions.filter(to_state=AgentState.FAILED).exists()


@pytest.mark.django_db
def test_enqueue_and_cron_task_deduplicate_per_meal_type_and_day(
    user,
    monkeypatch,
    django_capture_on_commit_callbacks,
):
    UserPreference.objects.create(
        user=user,
        meal_times={"BREAKFAST": "07:30", "LUNCH": "13:30", "DINNER": "20:00"},
    )
    fixed_now = datetime(2026, 11, 30, 13, 30, tzinfo=dt_timezone.utc)
    monkeypatch.setattr("apps.pantry.tasks.timezone.localtime", lambda: fixed_now)

    dispatched_runs = []
    monkeypatch.setattr(
        "apps.agent_core.tasks.run_scheduled_meal_task.delay",
        lambda run_id: dispatched_runs.append(run_id),
    )

    with django_capture_on_commit_callbacks(execute=True):
        first_count = generate_scheduled_meal_suggestions()

    assert first_count == 1
    assert len(dispatched_runs) == 1
    run = AgentRun.objects.get(id=dispatched_runs[0])
    assert run.trigger_context["meal_type"] == MealType.LUNCH
    assert run.trigger_context["scheduled_date"] == "2026-11-30"

    # Simulate completion and verify second cron tick on the same day does not enqueue another run
    run.current_state = AgentState.COMMITTED
    run.save(update_fields=["current_state"])

    with django_capture_on_commit_callbacks(execute=True):
        second_count = generate_scheduled_meal_suggestions()

    assert second_count == 0
    assert AgentRun.objects.filter(
        user=user,
        run_type=AgentRunType.MEAL_PLAN,
        trigger_context__source="scheduled",
    ).count() == 1
