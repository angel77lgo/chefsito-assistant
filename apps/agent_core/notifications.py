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
from apps.pantry.models import MealSuggestion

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
    """
    communication = ChannelCommunication.objects.create(
        user_id=user_id,
        channel=channel,
        direction=direction,
        delivery_status=delivery_status,
        content=content,
        related_run=related_run,
        related_meal=related_meal,
        metadata=metadata or {},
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
