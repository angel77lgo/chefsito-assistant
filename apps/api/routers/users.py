from ninja import Router
from ninja.errors import HttpError
from apps.api.schemas.users import TokenOut, UserLoginIn, UserOut, UserRegisterIn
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
            "created_at": user.created_at.isoformat(),
        },
    }
