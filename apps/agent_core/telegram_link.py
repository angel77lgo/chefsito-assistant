from apps.agent_core.models import (
    ChannelCommunication,
    CommunicationChannel,
    CommunicationDirection,
    DeliveryStatus,
)
from apps.agent_core.notifications import notify_user
from apps.pantry.models import User


def link_telegram_account(
    *, user: User, chat_id: str | None, message: str | None,
) -> ChannelCommunication:
    text = (message or "").strip() or (
        f"Hola {user.name or user.email}, tu cuenta de Chefsito quedó vinculada con Telegram."
    )
    chat_id = (chat_id or "").strip()
    comm = notify_user(
        user_id=user.id,
        content=text,
        channel=CommunicationChannel.TELEGRAM,
        direction=CommunicationDirection.OUTBOUND_PROACTIVE,
        metadata={"chat_id": chat_id} if chat_id else {},
    )
    if comm.delivery_status == DeliveryStatus.DELIVERED and chat_id:
        user.telegram_chat_id = chat_id
        user.save(update_fields=["telegram_chat_id"])
    return comm
