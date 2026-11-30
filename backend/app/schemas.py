from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from .models import User


class InputSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class NewPassword(InputSchema):
    password: str = Field(min_length=12, max_length=128, repr=False)

    @field_validator("password")
    @classmethod
    def require_non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("password cannot be blank")
        return value


class RegisterInput(NewPassword):
    username: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,31}$")
    email: EmailStr

    @field_validator("username", "email")
    @classmethod
    def lowercase(cls, value: str) -> str:
        return value.lower()


class LoginInput(InputSchema):
    identifier: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128, repr=False)


class Account(BaseModel):
    id: int
    username: str
    email: str
    roles: list[Literal["admin", "member"]]
    created_at: datetime

    @classmethod
    def from_user(cls, user: User):
        return cls(
            id=user.id, username=user.username, email=user.email,
            roles=sorted(role.name for role in user.roles),
            created_at=user.created_at.replace(tzinfo=timezone.utc),
        )


class AuthenticatedAccount(Account):
    csrf_token: str


class AdminUser(Account):
    status: str

    @classmethod
    def from_user(cls, user: User):
        return cls(**Account.from_user(user).model_dump(), status=user.status)


class AdminUserPage(BaseModel):
    items: list[AdminUser]
    total: int
    page: int
    page_size: int


class DashboardSummary(BaseModel):
    modules: dict[str, Literal["unavailable"]]


class AdminOverview(BaseModel):
    users: int
    administrators: int
    active_sessions: int
    database: Literal["ready"] = "ready"
