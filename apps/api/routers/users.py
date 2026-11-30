from ninja import Body, Router
from ninja.errors import HttpError
from apps.agent_core.models import (
    CommunicationChannel,
    CommunicationDirection,
    DeliveryStatus,
)
from apps.agent_core.notifications import notify_user
from apps.agent_core.telegram import handle_telegram_update
from apps.api.auth import JWTAuth
from apps.api.schemas.users import (
    TelegramTestIn,
    TelegramTestOut,
    TokenOut,
    UserLoginIn,
    UserOut,
    UserRegisterIn,
)
from apps.pantry.services.user_service import (
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    authenticate_user,
    register_user,
)

router = Router(tags=["users"])


@router.post("/register/", response={201: UserOut})
def register_user_endpoint(request, payload: UserRegisterIn):
    try:
        user = register_user(
            email=payload.email,
            name=payload.name,
            password=payload.password,
        )
    except EmailAlreadyRegisteredError as exc:
        raise HttpError(409, str(exc))

    return 201, {
        "id": str(user.id),
        "email": user.email,
        "name": user.name,
        "is_active": user.is_active,
        "telegram_chat_id": user.telegram_chat_id,
        "created_at": user.created_at.isoformat(),
    }


@router.post("/login/", response=TokenOut)
def login_user_endpoint(request, payload: UserLoginIn):
    try:
        auth_data = authenticate_user(email=payload.email, password=payload.password)
    except InvalidCredentialsError as exc:
        raise HttpError(401, str(exc))

    user = auth_data["user"]
    return {
        "access_token": auth_data["access_token"],
        "refresh_token": auth_data["refresh_token"],
        "token_type": auth_data["token_type"],
        "user": {
            "id": str(user.id),
            "email": user.email,
            "name": user.name,
            "is_active": user.is_active,
            "telegram_chat_id": user.telegram_chat_id,
            "created_at": user.created_at.isoformat(),
        },
    }


@router.post("/telegram/link/", response=TelegramTestOut, auth=JWTAuth())
def link_telegram_endpoint(request, payload: TelegramTestIn):
    user = request.auth
    text = (payload.message or "").strip() or (
        f"Hola {user.name or user.email}, tu cuenta de Chefsito quedó vinculada con Telegram."
    )
    chat_id = (payload.chat_id or "").strip()
    metadata = {"chat_id": chat_id} if chat_id else {}
    comm = notify_user(
        user_id=user.id,
        content=text,
        channel=CommunicationChannel.TELEGRAM,
        direction=CommunicationDirection.OUTBOUND_PROACTIVE,
        metadata=metadata,
    )
    if comm.delivery_status == DeliveryStatus.DELIVERED and chat_id:
        user.telegram_chat_id = chat_id
        user.save(update_fields=["telegram_chat_id"])
    return {
        "status": comm.delivery_status,
        "communication_id": str(comm.id),
        "telegram_message_id": comm.metadata.get("telegram_message_id"),
        "error": comm.metadata.get("telegram_error"),
    }


@router.post("/telegram/webhook/")
def telegram_webhook_endpoint(request, payload: dict = Body(...)):
    handle_telegram_update(payload)
    return {"ok": True}
