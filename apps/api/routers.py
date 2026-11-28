from ninja import NinjaAPI, Schema
from ninja.errors import HttpError
from pydantic import Field
from apps.pantry.services import (
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
    authenticate_user,
    register_user,
)

api = NinjaAPI(title="Chefsito Assistant API", version="1.0.0")


class UserRegisterIn(Schema):
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    name: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)


class UserLoginIn(Schema):
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(..., min_length=1)


class UserOut(Schema):
    id: str
    email: str
    name: str
    is_active: bool
    created_at: str


class TokenOut(Schema):
    access_token: str
    refresh_token: str
    token_type: str
    user: UserOut


@api.post("/users/register/", response={201: UserOut})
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


@api.post("/users/login/", response=TokenOut)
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
