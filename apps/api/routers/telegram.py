import hmac
import logging
from typing import Any
from django.conf import settings
from ninja import Body, Router
from ninja.errors import HttpError
from apps.agent_core.telegram import handle_telegram_update

logger = logging.getLogger(__name__)

router = Router(tags=["telegram"])


@router.post("/webhook/")
def telegram_webhook(request, payload: dict[str, Any] = Body(...)):
    """Receives incoming Telegram Bot API webhook updates."""
    expected_secret = (getattr(settings, "TELEGRAM_WEBHOOK_SECRET", "") or "").strip()
    received_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not expected_secret or not hmac.compare_digest(
        received_secret.encode(), expected_secret.encode(),
    ):
        raise HttpError(403, "Invalid Telegram webhook secret token.")

    try:
        handle_telegram_update(payload)
    except Exception:
        logger.exception("Error processing Telegram webhook update")
        raise HttpError(500, "Failed to process Telegram update.")

    return {"ok": True}
