from typing import Optional
from ninja import Schema
from pydantic import Field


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
    telegram_chat_id: str = ""
    created_at: str


class TokenOut(Schema):
    access_token: str
    refresh_token: str
    token_type: str
    user: UserOut


class TelegramTestIn(Schema):
    chat_id: Optional[str] = None
    message: Optional[str] = None


class TelegramTestOut(Schema):
    status: str
    communication_id: str
    telegram_message_id: Optional[int] = None
    error: Optional[str] = None
