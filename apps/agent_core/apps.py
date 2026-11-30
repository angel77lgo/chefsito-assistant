import logging
import os
import sys
import threading
import time
from django.apps import AppConfig

logger = logging.getLogger(__name__)


def _telegram_polling_loop() -> None:
    from django.conf import settings
    from apps.agent_core.telegram import get_telegram_updates, handle_telegram_update

    if not getattr(settings, "TELEGRAM_BOT_TOKEN", ""):
        return

    logger.info("Starting background Telegram polling thread...")
    offset = None
    while True:
        try:
            updates = get_telegram_updates(offset=offset, timeout=30)
            for update in updates:
                offset = update["update_id"] + 1
                handle_telegram_update(update)
        except Exception as exc:
            logger.warning("Telegram polling error: %s", exc)
            time.sleep(3)


class AgentCoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.agent_core"

    def ready(self) -> None:
        from django.conf import settings

        if getattr(settings, "TELEGRAM_USE_WEBHOOK", False):
            return

        is_runserver = "runserver" in sys.argv
        is_main_process = os.environ.get("RUN_MAIN") == "true" or "--noreload" in sys.argv
        if is_runserver and is_main_process:
            thread = threading.Thread(
                target=_telegram_polling_loop,
                name="telegram-polling",
                daemon=True,
            )
            thread.start()
