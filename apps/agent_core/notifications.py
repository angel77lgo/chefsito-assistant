import logging
from typing import Any, Optional
from uuid import UUID
from apps.agent_core.models import (
    AgentRun,
    ChannelCommunication,
    CommunicationChannel,
    CommunicationDirection,
    DeliveryStatus,
)
from apps.agent_core.telegram import send_telegram_message
from apps.pantry.models import MealSuggestion, User

logger = logging.getLogger(__name__)


def notify_user(
    *,
    user_id: str | UUID,
    content: str,
    channel: str = CommunicationChannel.WEB_PANEL,
    direction: str = CommunicationDirection.OUTBOUND_PROACTIVE,
    delivery_status: str = DeliveryStatus.DELIVERED,
    related_run: Optional[AgentRun] = None,
    related_meal: Optional[MealSuggestion] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> ChannelCommunication:
    """
    Creates and logs a reusable user notification via ChannelCommunication.
    When channel is TELEGRAM and direction is OUTBOUND_PROACTIVE, dispatches
    the message via the Telegram Bot API.
    """
    resolved_metadata = dict(metadata or {})
    resolved_status = delivery_status

    if (
        channel == CommunicationChannel.TELEGRAM
        and direction == CommunicationDirection.OUTBOUND_PROACTIVE
    ):
        try:
            chat_id = resolved_metadata.get("chat_id") or (
                User.objects.filter(id=user_id)
                .values_list("telegram_chat_id", flat=True)
                .first()
            )
            tg_result = send_telegram_message(
                content,
                chat_id=chat_id,
                parse_mode=resolved_metadata.get("parse_mode"),
            )
            resolved_status = DeliveryStatus.DELIVERED
            if "message_id" in tg_result:
                resolved_metadata["telegram_message_id"] = tg_result["message_id"]
        except Exception as exc:
            logger.exception("Failed to send Telegram notification for user_id=%s", user_id)
            resolved_status = DeliveryStatus.FAILED
            resolved_metadata["telegram_error"] = str(exc)

    communication = ChannelCommunication.objects.create(
        user_id=user_id,
        channel=channel,
        direction=direction,
        delivery_status=resolved_status,
        content=content,
        related_run=related_run,
        related_meal=related_meal,
        metadata=resolved_metadata,
    )
    if related_run:
        from apps.agent_core.tracer import WorkflowTracer
        WorkflowTracer.for_run(related_run).transition(
            to_state=related_run.current_state,
            reasoning_summary="Workflow notification recorded.",
            metadata={"stage": "delivery", "channel": channel,
                      "communication_id": str(communication.id),
                      "delivery_status": resolved_status},
        )
    logger.info(
        "User notification created | id=%s user_id=%s channel=%s run_id=%s meal_id=%s",
        communication.id,
        user_id,
        channel,
        related_run.id if related_run else None,
        related_meal.id if related_meal else None,
    )
    return communication
