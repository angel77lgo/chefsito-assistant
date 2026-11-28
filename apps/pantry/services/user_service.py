from datetime import datetime, timedelta, timezone
import jwt
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from apps.pantry.services.image_service import (
    ImageTooLargeError,
    InvalidImageError,
    process_image,
)
from apps.pantry.models import User, UserImage, UserPreference


class EmailAlreadyRegisteredError(Exception):
    """Raised when attempting to register an email that already exists."""


class InvalidCredentialsError(Exception):
    """Raised when email or password authentication fails."""


@transaction.atomic
def register_user(*, email: str, name: str, password: str) -> User:
    """
    Registers a new user with a hashed password and initializes their default
    UserPreference atomically.
    """
    normalized_email = email.strip().lower()
    if User.objects.filter(email=normalized_email).exists():
        raise EmailAlreadyRegisteredError(
            f"Email '{normalized_email}' is already registered."
        )

    user = User.objects.create(
        email=normalized_email,
        name=name.strip(),
        password=make_password(password),
    )
    UserPreference.objects.create(user=user)
    return user


def authenticate_user(*, email: str, password: str) -> dict:
    """
    Validates user credentials and returns signed JWT access & refresh tokens.
    """
    normalized_email = email.strip().lower()
    user = User.objects.filter(email=normalized_email, is_active=True).first()
    if user is None or not check_password(password, user.password):
        raise InvalidCredentialsError("Invalid email or password.")

    now = datetime.now(timezone.utc)
    access_payload = {
        "sub": str(user.id),
        "email": user.email,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=60),
    }
    refresh_payload = {
        "sub": str(user.id),
        "type": "refresh",
        "iat": now,
        "exp": now + timedelta(days=7),
    }

    return {
        "access_token": jwt.encode(access_payload, settings.SECRET_KEY, algorithm="HS256"),
        "refresh_token": jwt.encode(refresh_payload, settings.SECRET_KEY, algorithm="HS256"),
        "token_type": "bearer",
        "user": user,
    }


def upload_user_image(*, user: User, data: bytes, content_type: str | None) -> dict:
    """
    Delegates image validation and upload to image_service under the user's prefix,
    and records the resulting URL in UserImage.
    """
    result = process_image(
        prefix=f"users/{user.id}",
        data=data,
        content_type=content_type,
    )
    UserImage.objects.create(user=user, url=result["url"])
    return result
