from ninja import NinjaAPI, Schema
from ninja.errors import HttpError
from pydantic import Field
from apps.pantry.services import EmailAlreadyRegisteredError, register_user

api = NinjaAPI(title="Chefsito Assistant API", version="1.0.0")


class UserRegisterIn(Schema):
    email: str = Field(..., pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    name: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)


class UserOut(Schema):
    id: str
    email: str
    name: str
    is_active: bool
    created_at: str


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
