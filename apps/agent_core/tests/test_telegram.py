import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from apps.agent_core.models import (
    AgentRun,
    AgentRunType,
    AgentState,
    CommunicationChannel,
    CommunicationDirection,
    DeliveryStatus,
)
from apps.agent_core.notifications import notify_user
from apps.agent_core.telegram import (
    TelegramConfigError,
    TelegramSendError,
    send_telegram_message,
)
from apps.pantry.models import User
from apps.agent_core.llm_port import DeterministicMockLLMPort
from apps.agent_core.models import ChannelCommunication
from apps.agent_core.telegram import handle_telegram_update
from apps.pantry.models import PantryItem, MealSuggestion, MealStatus


def _mock_urlopen_response(payload: dict):
    response = MagicMock()
    response.read.return_value = json.dumps(payload).encode("utf-8")
    response.__enter__.return_value = response
    response.__exit__.return_value = False
    return response


def test_send_telegram_message_success(settings):
    settings.TELEGRAM_BOT_TOKEN = "123456:ABC-DEF"
    settings.TELEGRAM_CHAT_ID = "987654321"

    with patch("apps.agent_core.telegram.urllib.request.urlopen") as mock_urlopen:
        mock_urlopen.return_value = _mock_urlopen_response(
            {"ok": True, "result": {"message_id": 42, "text": "Hola!"}}
        )
        result = send_telegram_message("Hola!")

    assert result["message_id"] == 42
    req = mock_urlopen.call_args[0][0]
    assert req.full_url == "https://api.telegram.org/bot123456:ABC-DEF/sendMessage"
    assert json.loads(req.data.decode("utf-8")) == {
        "chat_id": "987654321",
        "text": "Hola!",
    }


def test_send_telegram_message_missing_token_raises(settings):
    settings.TELEGRAM_BOT_TOKEN = ""
    settings.TELEGRAM_CHAT_ID = "987654321"

    with pytest.raises(TelegramConfigError, match="TELEGRAM_BOT_TOKEN"):
        send_telegram_message("Hola!")


def test_send_telegram_message_missing_chat_id_raises(settings):
    settings.TELEGRAM_BOT_TOKEN = "123456:ABC-DEF"
    settings.TELEGRAM_CHAT_ID = ""

    with pytest.raises(TelegramConfigError, match="TELEGRAM_CHAT_ID"):
        send_telegram_message("Hola!")


def test_send_telegram_message_http_error_raises(settings):
    settings.TELEGRAM_BOT_TOKEN = "123456:ABC-DEF"
    settings.TELEGRAM_CHAT_ID = "987654321"

    http_error = urllib.error.HTTPError(
        url="https://api.telegram.org/bot123456:ABC-DEF/sendMessage",
        code=400,
        msg="Bad Request",
        hdrs=None,
        fp=io.BytesIO(b'{"ok":false,"description":"Bad Request: chat not found"}'),
    )
    with patch("apps.agent_core.telegram.urllib.request.urlopen", side_effect=http_error):
        with pytest.raises(TelegramSendError, match="HTTP 400"):
            send_telegram_message("Hola!")


@pytest.mark.django_db
def test_notify_user_telegram_success(settings):
    settings.TELEGRAM_BOT_TOKEN = "123456:ABC-DEF"
    settings.TELEGRAM_CHAT_ID = "987654321"
    user = User.objects.create(email="tg-ok@example.com")

    with patch("apps.agent_core.telegram.urllib.request.urlopen") as mock_urlopen:
        mock_urlopen.return_value = _mock_urlopen_response(
            {"ok": True, "result": {"message_id": 77}}
        )
        comm = notify_user(
            user_id=user.id,
            content="Tu cena está lista",
            channel=CommunicationChannel.TELEGRAM,
            direction=CommunicationDirection.OUTBOUND_PROACTIVE,
        )

    assert comm.delivery_status == DeliveryStatus.DELIVERED
    assert comm.metadata["telegram_message_id"] == 77


@pytest.mark.django_db
def test_notify_user_telegram_failure_marks_failed(settings):
    settings.TELEGRAM_BOT_TOKEN = ""
    settings.TELEGRAM_CHAT_ID = ""
    user = User.objects.create(email="tg-fail@example.com")

    comm = notify_user(
        user_id=user.id,
        content="Tu cena está lista",
        channel=CommunicationChannel.TELEGRAM,
        direction=CommunicationDirection.OUTBOUND_PROACTIVE,
    )

    assert comm.delivery_status == DeliveryStatus.FAILED
    assert "TELEGRAM_BOT_TOKEN" in comm.metadata["telegram_error"]


@pytest.fixture
def conversation():
    user = User.objects.create(email="conversation@example.com", telegram_chat_id="123")
    with patch("apps.agent_core.conversational_agent.get_llm_port",
               return_value=DeterministicMockLLMPort()), patch(
                   "apps.agent_core.telegram.send_telegram_message",
                   return_value={"message_id": 99}) as send:
        def message(text):
            handle_telegram_update({"message": {"chat": {"id": 123}, "text": text,
                                                "message_id": 1}})
        yield user, message, send


@pytest.mark.django_db
def test_telegram_adds_and_increments_pantry(conversation):
    user, message, _ = conversation
    message("agrega 2 kg de arroz")
    message("agrega 1 kg de arroz")
    item = PantryItem.objects.get(user=user)
    assert item.normalized_name == "arroz"
    assert item.quantity == 3
    assert item.unit == "kg"
    assert item.category == "PANTRY"
    runs = list(AgentRun.objects.filter(user=user).order_by("created_at"))
    assert len(runs) == 2
    for run, operation, quantity in zip(runs, ["created", "updated"], ["2.0", "3.00"]):
        assert run.run_type == AgentRunType.CONVERSATION
        assert run.current_state == AgentState.COMMITTED
        stages = {
            transition.metadata["stage"]: transition.metadata
            for transition in run.transitions.all() if "stage" in transition.metadata
        }
        assert list(stages) == [
            "decision", "pantry_intent", "pantry_validation", "pantry_persistence",
            "response", "delivery",
        ]
        assert stages["decision"]["intent"] == "add_pantry"
        assert stages["decision"]["item_count"] == 1
        assert stages["response"]["intent"] == "add_pantry"
        assert stages["response"]["delivery_status"] == DeliveryStatus.PENDING
        assert stages["pantry_intent"]["intent"] == "add_pantry"
        assert stages["pantry_intent"]["items"][0]["name"] == "arroz"
        assert stages["pantry_validation"]["validation"] == "passed"
        assert stages["pantry_validation"]["expiry_policy"] == "default_seven_days"
        result = stages["pantry_persistence"]["items"][0]
        assert result["operation"] == operation
        assert result["id"] == str(item.id)
        assert float(result["quantity"]) == float(quantity)
        assert result["unit"] == item.unit
        assert result["expires_at"] == stages["pantry_validation"]["expires_at"]
        assert stages["delivery"]["delivery_status"] == DeliveryStatus.DELIVERED
    assert item.expires_at.isoformat() == result["expires_at"]


@pytest.mark.django_db
def test_telegram_suggests_real_validated_meal(conversation):
    from apps.agent_core.meal_agent import execute_meal_plan_run
    user, message, send = conversation
    message("agrega 2 kg de arroz")
    with patch("apps.agent_core.meal_agent.execute_meal_plan_run",
               wraps=execute_meal_plan_run) as execute:
        message("qué puedo cocinar")
    execute.assert_called_once()
    meal = MealSuggestion.objects.get(user=user)
    assert meal.run.current_state == "COMMITTED"
    assert meal.ingredients[0]["name"] == "arroz"
    assert meal.title in send.call_args.args[0]
    assert PantryItem.objects.get(user=user).quantity == 2
    assert send.call_count == 2  # meal workflow logs its own WEB_PANEL notification


@pytest.mark.django_db
def test_telegram_cooked_confirmation_deducts_only_once(conversation):
    user, message, send = conversation
    message("agrega 2 kg de arroz")
    message("qué puedo cocinar")
    message("ya lo cociné")
    assert PantryItem.objects.get(user=user).quantity == 1
    assert MealSuggestion.objects.get(user=user).status == MealStatus.COOKED
    cooked_reply = send.call_args.args[0]
    assert "¡Excelente trabajo!" in cooked_reply
    assert "¿Qué te pareció?" in cooked_reply
    assert "arroz" in cooked_reply
    message("ya lo cociné")
    assert PantryItem.objects.get(user=user).quantity == 1


@pytest.mark.django_db
def test_telegram_logs_inbound_and_outbound(conversation):
    user, message, _ = conversation
    message("hola")
    logs = list(ChannelCommunication.objects.filter(user=user).order_by("created_at"))
    assert [c.direction for c in logs] == [
        CommunicationDirection.INBOUND, CommunicationDirection.OUTBOUND_REPLY]
    assert all(c.channel == CommunicationChannel.TELEGRAM for c in logs)
    assert logs[0].content == "hola"
    assert logs[1].delivery_status == DeliveryStatus.DELIVERED
    assert logs[1].metadata["telegram_message_id"] == 99


@pytest.mark.django_db
def test_telegram_failed_reply_is_logged(conversation):
    user, message, send = conversation
    send.side_effect = TelegramSendError("offline")
    with pytest.raises(TelegramSendError):
        message("hola")
    assert ChannelCommunication.objects.get(
        user=user, direction=CommunicationDirection.OUTBOUND_REPLY
    ).delivery_status == DeliveryStatus.FAILED


@pytest.mark.django_db
def test_telegram_start_and_unlinked_preserved():
    with patch("apps.agent_core.telegram.send_telegram_message") as send:
        handle_telegram_update({"message": {"chat": {"id": 456}, "text": "/start"}})
        assert "456" in send.call_args.args[0]
        handle_telegram_update({"message": {"chat": {"id": 456}, "text": "hola"}})
        assert "aún no está vinculada" in send.call_args.args[0]
    assert not ChannelCommunication.objects.exists()
    assert not AgentRun.objects.exists()


@pytest.mark.django_db
def test_telegram_turns_are_linked_and_visible_without_message_content(conversation):
    from apps.api.routers.workflows import list_user_workflows, get_workflow_graph_detail

    user, message, _ = conversation
    private_text = "private inbound message"
    private_reply = "private outbound message"
    with patch("apps.agent_core.conversational_agent.run_conversation",
               return_value=(private_reply, {"intent": "freeform", "arbitrary": private_text})):
        message(private_text)
        message(private_text)

    runs = list(AgentRun.objects.filter(user=user))
    assert len(runs) == 2
    summaries = list_user_workflows(user)
    assert len(summaries) == 2
    assert all(s.status == "completed" and s.trigger_source == "telegram" for s in summaries)
    for run in runs:
        assert run.run_type == AgentRunType.CONVERSATION
        assert run.current_state == AgentState.COMMITTED
        assert run.trigger_context == {"source": "telegram", "channel": "TELEGRAM"}
        assert list(run.transitions.values_list("to_state", flat=True)) == [
            AgentState.PERCEIVING, AgentState.PLANNING, AgentState.PLANNING,
            AgentState.COMMITTED,
        ]
        # The conversation engine is mocked here; its decision stage is covered above.
        stages = [transition.metadata for transition in run.transitions.all()
                  if "stage" in transition.metadata]
        assert [stage["stage"] for stage in stages] == ["response", "delivery"]
        assert stages[0]["intent"] == "freeform"
        assert stages[0]["delivery_status"] == DeliveryStatus.PENDING
        assert all(stage["delivery_status"] == DeliveryStatus.DELIVERED for stage in stages[1:])
        assert set(run.communications.values_list("direction", flat=True)) == {
            CommunicationDirection.INBOUND, CommunicationDirection.OUTBOUND_REPLY,
        }
        detail = get_workflow_graph_detail(user, str(run.id))
        serialized = detail.model_dump_json()
        assert private_text not in serialized
        assert private_reply not in serialized
        assert detail.status == "completed"
        assert detail.final_output is None
        assert len(detail.edges) == run.transitions.count() == 4


@pytest.mark.django_db
@pytest.mark.parametrize("error", [ValueError("private input"), RuntimeError("private input")])
def test_telegram_processing_failure_is_traced_without_exception_content(conversation, error):
    from apps.api.routers.workflows import get_workflow_graph_detail

    user, message, _ = conversation
    with patch("apps.agent_core.conversational_agent.run_conversation", side_effect=error):
        message("private input")
    run = AgentRun.objects.get(user=user)
    assert run.current_state == AgentState.FAILED
    assert run.transitions.last().to_state == AgentState.FAILED
    assert run.communications.count() == 2
    assert run.communications.get(
        direction=CommunicationDirection.OUTBOUND_REPLY,
    ).delivery_status == DeliveryStatus.DELIVERED
    detail = get_workflow_graph_detail(user, str(run.id))
    assert detail.status == "failed"
    assert "private input" not in detail.model_dump_json()


@pytest.mark.django_db
def test_telegram_send_failure_is_traced_without_exception_content(conversation):
    from apps.api.routers.workflows import get_workflow_graph_detail

    user, message, send = conversation
    send.side_effect = TelegramSendError("private reply")
    with pytest.raises(TelegramSendError):
        message("hola")
    run = AgentRun.objects.get(user=user)
    assert run.current_state == AgentState.FAILED
    assert run.error_reason == "Telegram reply delivery failed."
    assert run.transitions.last().from_state == AgentState.PLANNING
    assert run.communications.count() == 2
    assert run.communications.get(
        direction=CommunicationDirection.OUTBOUND_REPLY,
    ).delivery_status == DeliveryStatus.FAILED
    detail = get_workflow_graph_detail(user, str(run.id))
    assert detail.status == "failed"
    assert "private reply" not in detail.model_dump_json()


@pytest.fixture(params=["/api/v1/telegram/webhook/", "/api/v1/users/telegram/webhook/"])
def webhook_url(request):
    return request.param


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("configured_secret", "header"),
    [
        ("super-secret-token", {"HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN": "wrong-token"}),
        ("super-secret-token", {}),
        ("", {}),
    ],
)
def test_telegram_webhook_rejects_invalid_secret(client, settings, webhook_url, configured_secret, header):
    settings.TELEGRAM_WEBHOOK_SECRET = configured_secret
    with patch("apps.api.routers.telegram.handle_telegram_update") as mock_handle:
        response = client.post(
            webhook_url,
            data=json.dumps({"update_id": 1}),
            content_type="application/json",
            **header,
        )
    assert response.status_code == 403
    mock_handle.assert_not_called()


@pytest.mark.django_db
def test_telegram_webhook_accepts_valid_secret_and_json_body(client, settings, webhook_url):
    settings.TELEGRAM_WEBHOOK_SECRET = "super-secret-token"
    payload = {"update_id": 1, "message": {"chat": {"id": 456}, "text": "/start"}}
    with patch("apps.api.routers.telegram.handle_telegram_update") as mock_handle:
        response = client.post(
            webhook_url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="super-secret-token",
        )
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    mock_handle.assert_called_once_with(payload)
