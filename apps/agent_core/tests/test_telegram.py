import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from apps.agent_core.models import (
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
