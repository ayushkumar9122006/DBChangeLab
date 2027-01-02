from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator

DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    display_name: DisplayName
    invitation: str | None = Field(
        None, min_length=40, max_length=200, description="Token of an invitation to this address."
    )

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, v: str) -> str:
        return v.strip().lower()


class SignInOptionsOut(BaseModel):
    sso_label: str | None = Field(description="Name of the single sign-on provider, if any.")


class SsoCode(BaseModel):
    code: str = Field(min_length=6, max_length=32)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    code: str | None = Field(
        None,
        min_length=6,
        max_length=32,
        description="Authenticator or recovery code, after an `mfa_required` answer.",
    )

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, v: str) -> str:
        return v.strip().lower()


class EmailToken(BaseModel):
    token: str = Field(min_length=20, max_length=200)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str
    created_at: datetime
    email_verified_at: datetime | None
    must_verify_email: bool = Field(
        False, description="Nothing else works until the email address is confirmed."
    )


class PasswordConfirm(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class MfaCode(BaseModel):
    code: str = Field(min_length=6, max_length=7)


class MfaDisable(PasswordConfirm):
    code: str = Field(min_length=6, max_length=32)


class MfaSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str] = Field(description="Shown once; each works once.")


class AccountSecurityOut(BaseModel):
    mfa_enabled: bool
    recovery_codes_left: int
    email_verified: bool
    email_delivery: bool = Field(description="Whether this server can send email.")


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class PasswordResetRequest(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, v: str) -> str:
        return v.strip().lower()


class PasswordResetConfirm(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    new_password: str = Field(min_length=12, max_length=128)


class SessionOut(BaseModel):
    id: uuid.UUID
    created_at: datetime
    last_seen_at: datetime
    ip_address: str | None
    user_agent: str | None
    current: bool
