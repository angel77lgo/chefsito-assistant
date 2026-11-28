from django.contrib.auth.hashers import make_password
from django.db import transaction
from apps.pantry.models import User, UserPreference


class EmailAlreadyRegisteredError(Exception):
    """Raised when attempting to register an email that already exists."""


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
