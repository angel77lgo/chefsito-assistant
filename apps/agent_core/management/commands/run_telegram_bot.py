import logging
import time
from django.core.management.base import BaseCommand
from apps.agent_core.telegram import get_telegram_updates, handle_telegram_update

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Runs the Telegram bot using long polling to reply to /start and incoming messages."

    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS("Telegram bot polling started. Press Ctrl+C to stop."))
        offset = None
        while True:
            try:
                updates = get_telegram_updates(offset=offset, timeout=30)
                for update in updates:
                    offset = update["update_id"] + 1
                    handle_telegram_update(update)
            except KeyboardInterrupt:
                self.stdout.write("Telegram bot polling stopped.")
                break
            except Exception as exc:
                logger.exception("Error in Telegram polling loop: %s", exc)
                time.sleep(3)
