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

    from apps.agent_core.llm_port import get_llm_port
    from apps.pantry.models import PantryItem, User

    user = User.objects.filter(telegram_chat_id=str(chat_id)).first()
    if not user:
        reply = (
            f"¡Hola {first_name}! 👋 Soy *Chefsito*, tu asistente personal de cocina y despensa.\n\n"
            "Tu cuenta aún no está vinculada. Para vincularla en la web, usa tu Chat ID:\n"
            f"`{chat_id}`"
        )
        send_telegram_message(reply, chat_id=str(chat_id), parse_mode="Markdown")
        return

    pantry_qs = PantryItem.objects.filter(user=user, quantity__gt=0).order_by("name")[:20]
    pantry_summary = ", ".join(
        f"{item.name} ({item.quantity} {item.unit})" for item in pantry_qs
    ) or "despensa vacía"

    system_prompt = (
        f"Eres Chefsito, un asistente personal de cocina y despensa amigable y directo en Telegram. "
        f"Hablas con {user.name or user.email}. "
        f"Si el usuario te saluda (hola, buenos días, etc.), preséntate brevemente como Chefsito y dile en qué puedes ayudarle. "
        f"Su despensa actual tiene: {pantry_summary}. "
        f"Responde de forma natural, breve y útil en español."
    )

    try:
        reply = get_llm_port().chat(prompt=text, system_prompt=system_prompt)
    except Exception:
        logger.exception("Failed to generate Telegram reply for user_id=%s", user.id)
        reply = "Tuve un problema al consultar tu asistente. Intenta de nuevo en un momento."

    send_telegram_message(reply, chat_id=str(chat_id))
