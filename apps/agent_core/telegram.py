import json
import logging
import urllib.error
import urllib.request
from typing import Any, Optional

from django.conf import settings

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"


class TelegramConfigError(ValueError):
    """Raised when Telegram bot token or chat_id is missing."""


class TelegramSendError(RuntimeError):
    """Raised when the Telegram Bot API returns an error or network fails."""


def send_telegram_message(
    text: str,
    *,
    chat_id: Optional[str] = None,
    parse_mode: Optional[str] = None,
    bot_token: Optional[str] = None,
    timeout: int = 10,
) -> dict[str, Any]:
    """
    Sends a text message to a Telegram chat using the Telegram Bot API.

    Args:
        text: Message body to send.
        chat_id: Target Telegram chat ID. Defaults to settings.TELEGRAM_CHAT_ID.
        parse_mode: Optional Telegram parse_mode (e.g. "MarkdownV2", "HTML").
        bot_token: Bot token. Defaults to settings.TELEGRAM_BOT_TOKEN.
        timeout: HTTP request timeout in seconds.

    Returns:
        The ``result`` dict returned by Telegram's ``sendMessage`` endpoint.
    """
    token = (bot_token or getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    target_chat_id = str(chat_id or getattr(settings, "TELEGRAM_CHAT_ID", "") or "").strip()

    if not token:
        raise TelegramConfigError("TELEGRAM_BOT_TOKEN is not configured.")
    if not target_chat_id:
        raise TelegramConfigError("TELEGRAM_CHAT_ID is not configured.")
    if not text or not text.strip():
        raise ValueError("Telegram message text cannot be empty.")

    payload: dict[str, Any] = {
        "chat_id": target_chat_id,
        "text": text,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode

    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        raise TelegramSendError(
            f"Telegram API HTTP {exc.code}: {error_body}"
        ) from exc
    except urllib.error.URLError as exc:
        raise TelegramSendError(f"Telegram API connection error: {exc.reason}") from exc

    try:
        body = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise TelegramSendError(f"Invalid JSON response from Telegram: {raw_body}") from exc

    if not body.get("ok"):
        description = body.get("description", "Unknown Telegram API error")
        raise TelegramSendError(f"Telegram API error: {description}")

    result = body.get("result", {})
    logger.info(
        "Telegram message sent | chat_id=%s message_id=%s",
        target_chat_id,
        result.get("message_id"),
    )
    return result


def get_telegram_updates(
    *,
    offset: Optional[int] = None,
    timeout: int = 30,
    bot_token: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Fetches incoming updates from Telegram Bot API using long polling."""
    token = (bot_token or getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    if not token:
        raise TelegramConfigError("TELEGRAM_BOT_TOKEN is not configured.")

    payload: dict[str, Any] = {"timeout": timeout}
    if offset is not None:
        payload["offset"] = offset

    url = f"{TELEGRAM_API_BASE}/bot{token}/getUpdates"
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=timeout + 5) as response:
        body = json.loads(response.read().decode("utf-8"))

    if not body.get("ok"):
        raise TelegramSendError(f"Telegram getUpdates error: {body.get('description')}")

    return body.get("result", [])


def handle_telegram_update(update: dict[str, Any]) -> None:
    """Handles an incoming Telegram update and replies with the user's chat_id."""
    message = update.get("message") or update.get("edited_message")
    if not isinstance(message, dict):
        return

    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return

    text = (message.get("text") or "").strip()
    first_name = (message.get("from") or {}).get("first_name") or "Chef"

    if text.startswith("/start"):
        reply = (
            f"¡Hola {first_name}! 👋 Soy *Chefsito*, tu asistente personal de cocina y despensa.\n\n"
            "Puedo ayudarte a revisar lo que tienes en tu despensa, sugerirte recetas según tus ingredientes "
            "y avisarte cuando algo esté por caducar.\n\n"
            f"Para vincular tu cuenta en la web, usa tu Chat ID:\n`{chat_id}`"
        )
        send_telegram_message(reply, chat_id=str(chat_id), parse_mode="Markdown")
        return

    from apps.agent_core.conversational_agent import run_conversation
    from apps.agent_core.models import (
        AgentRunType, AgentState,
        ChannelCommunication, CommunicationChannel, CommunicationDirection, DeliveryStatus,
    )
    from apps.agent_core.tracer import WorkflowTracer
    from apps.pantry.models import User

    user = User.objects.filter(telegram_chat_id=str(chat_id)).first()
    if not user:
        reply = (
            f"¡Hola {first_name}! 👋 Soy *Chefsito*, tu asistente personal de cocina y despensa.\n\n"
            "Tu cuenta aún no está vinculada. Para vincularla en la web, usa tu Chat ID:\n"
            f"`{chat_id}`"
        )
        send_telegram_message(reply, chat_id=str(chat_id), parse_mode="Markdown")
        return

    if not text:
        return
    tracer = WorkflowTracer.start(
        user=user,
        run_type=AgentRunType.CONVERSATION,
        initial_state=AgentState.IDLE,
        trigger_context={"source": "telegram", "channel": CommunicationChannel.TELEGRAM},
    )
    tracer.transition(
        to_state=AgentState.PERCEIVING,
        reasoning_summary="Telegram conversation turn received.",
    )
    ChannelCommunication.objects.create(
        user=user, channel=CommunicationChannel.TELEGRAM,
        direction=CommunicationDirection.INBOUND, content=text,
        related_run=tracer.run,
        metadata={"chat_id": str(chat_id), "telegram_message_id": message.get("message_id")},
    )

    metadata = {"chat_id": str(chat_id)}
    processing_failed = False
    try:
        tracer.transition(
            to_state=AgentState.PLANNING,
            reasoning_summary="Processing conversation turn.",
        )
        reply, agent_metadata = run_conversation(user=user, message_text=text, tracer=tracer)
        metadata.update(agent_metadata)
        if agent_metadata.get("intent"):
            tracer.transition(
                to_state=tracer.run.current_state,
                reasoning_summary="Conversation response prepared for Telegram.",
                metadata={"stage": "response", "intent": agent_metadata["intent"],
                          "delivery_status": DeliveryStatus.PENDING},
            )
    except ValueError:
        processing_failed = True
        tracer.fail(error_reason="Conversation action validation failed.")
        logger.exception("Invalid conversation action for user_id=%s", user.id)
        reply = "No pude aplicar esa acción. Comprueba la receta, el producto y la cantidad."
    except Exception:
        processing_failed = True
        tracer.fail(error_reason="Conversation processing failed.")
        logger.exception("Failed to generate Telegram reply for user_id=%s", user.id)
        reply = "Tuve un problema al consultar tu asistente. Intenta de nuevo en un momento."

    outbound = ChannelCommunication.objects.create(
        user=user, channel=CommunicationChannel.TELEGRAM,
        direction=CommunicationDirection.OUTBOUND_REPLY, content=reply,
        related_run=tracer.run,
        delivery_status=DeliveryStatus.PENDING, metadata=metadata,
    )
    try:
        result = send_telegram_message(reply, chat_id=str(chat_id))
    except Exception as exc:
        tracer.fail(error_reason="Telegram reply delivery failed.",
                    metadata={"stage": "delivery", "delivery_status": DeliveryStatus.FAILED})
        outbound.delivery_status = DeliveryStatus.FAILED
        outbound.metadata["telegram_error"] = str(exc)
        outbound.save(update_fields=["delivery_status", "metadata"])
        raise
    outbound.delivery_status = DeliveryStatus.DELIVERED
    outbound.metadata["telegram_message_id"] = result.get("message_id")
    outbound.save(update_fields=["delivery_status", "metadata"])
    if not processing_failed:
        if tracer.run.current_state == AgentState.COMMITTED:
            tracer.transition(
                to_state=tracer.run.current_state,
                reasoning_summary="Conversation reply delivered.",
                metadata={"stage": "delivery", "delivery_status": DeliveryStatus.DELIVERED},
            )
        tracer.complete(
            reasoning_summary="Conversation turn processed and reply delivered.",
            metadata={"stage": "delivery", "delivery_status": DeliveryStatus.DELIVERED},
        )
