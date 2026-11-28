import jwt
from django.conf import settings
from ninja.security import HttpBearer
from apps.pantry.models import User


class JWTAuth(HttpBearer):
    """Authenticates requests using a signed JWT access token."""

    def authenticate(self, request, token: str):
        try:
            payload = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
        except jwt.PyJWTError:
            return None

        if payload.get("type") != "access":
            return None

        user_id = payload.get("sub")
        if not user_id:
            return None

        return User.objects.filter(id=user_id, is_active=True).first()
