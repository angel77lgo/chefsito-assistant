from ninja import File, NinjaAPI, Schema, UploadedFile
from ninja.errors import HttpError
from pydantic import Field
from apps.api.auth import JWTAuth
from apps.pantry.services.pantry_service import add_pantry_items_from_text
from apps.pantry.services.user_service import (
    EmailAlreadyRegisteredError,
    ImageTooLargeError,
    InvalidCredentialsError,
    InvalidImageError,
    authenticate_user,
    register_user,
    upload_user_image,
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


class ImageUploadOut(Schema):
    object_name: str
    url: str
    content_type: str
    size: int


class PantryTextIn(Schema):
    text: str = Field(..., min_length=1, max_length=4000)


class PantryItemOut(Schema):
    id: str
    name: str
    category: str
    quantity: float
    unit: str
    expires_at: str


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


@api.post("/images/upload/", auth=JWTAuth(), response={201: ImageUploadOut})
def upload_image_endpoint(request, file: UploadedFile = File(...)):
    try:
        result = upload_user_image(
            user=request.auth,
            data=file.read(),
            content_type=file.content_type,
        )
    except InvalidImageError as exc:
        raise HttpError(400, str(exc))
    except ImageTooLargeError as exc:
        raise HttpError(413, str(exc))

    return 201, result


@api.post("/pantry/text/", auth=JWTAuth(), response={201: list[PantryItemOut]})
def add_pantry_text_endpoint(request, payload: PantryTextIn):
    items = add_pantry_items_from_text(user=request.auth, text=payload.text)
    return 201, [
        {
            "id": str(item.id),
            "name": item.name,
            "category": item.category,
            "quantity": float(item.quantity),
            "unit": item.unit,
            "expires_at": item.expires_at.isoformat(),
        }
        for item in items
    ]
