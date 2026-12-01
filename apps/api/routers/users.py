from ninja import Router
from ninja.errors import HttpError
from apps.agent_core.telegram_link import link_telegram_account
from apps.api.auth import JWTAuth
from apps.api.routers.telegram import telegram_webhook
from apps.api.schemas.users import (
    TelegramTestIn,
    TelegramTestOut,
    TokenOut,
    UserLoginIn,
    UserOut,
    UserRegisterIn,
)
from apps.pantry.models import User
from apps.pantry.services.user_service import (
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    authenticate_user,
    register_user,
)

router = Router(tags=["users"])
router.post(
    "/telegram/webhook/", operation_id="apps_api_routers_users_telegram_webhook_endpoint",
)(telegram_webhook)


def _serialize_user(user: User) -> dict:
    return {
        "id": str(user.id),
        "email": user.email,
        "name": user.name,
        "is_active": user.is_active,
        "telegram_chat_id": user.telegram_chat_id,
        "created_at": user.created_at.isoformat(),
    }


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

    return 201, _serialize_user(user)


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
        "user": _serialize_user(user),
    }


@router.post("/telegram/link/", response=TelegramTestOut, auth=JWTAuth())
def link_telegram_endpoint(request, payload: TelegramTestIn):
    comm = link_telegram_account(
        user=request.auth, chat_id=payload.chat_id, message=payload.message,
    )
    return {
        "status": comm.delivery_status,
        "communication_id": str(comm.id),
        "telegram_message_id": comm.metadata.get("telegram_message_id"),
        "error": comm.metadata.get("telegram_error"),
    }
