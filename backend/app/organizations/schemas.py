from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator

from app.auth.permissions import Permission, Role
from app.core.text import SLUG_PATTERN

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Slug = Annotated[str, StringConstraints(pattern=SLUG_PATTERN, max_length=64)]


class OrganizationCreate(BaseModel):
    name: Name
    slug: Slug | None = None


class OrganizationUpdate(BaseModel):
    name: Name | None = None
    require_mfa: bool | None = Field(
        None, description="Shut out members who have not turned on two-factor authentication."
    )


class OrganizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    created_at: datetime
    require_mfa: bool


class MyOrganizationOut(OrganizationOut):
    role: Role
    permissions: list[Permission]


class MemberAdd(BaseModel):
    email: EmailStr
    role: Role = Role.VIEWER

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, v: str) -> str:
        return v.strip().lower()


class MemberUpdate(BaseModel):
    role: Role


class MemberOut(BaseModel):
    id: uuid.UUID = Field(description="Membership id")
    user_id: uuid.UUID
    email: str
    display_name: str
    role: Role
    created_at: datetime


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    role: Role
    created_at: datetime
    expires_at: datetime


class InvitationCreated(InvitationOut):
    link: str | None = Field(
        None, description="Only when the server cannot send email: pass it on yourself. Shown once."
    )


class InvitationToken(BaseModel):
    token: str = Field(min_length=40, max_length=200)


class InvitationAccepted(BaseModel):
    org_id: uuid.UUID


class InvitationPreview(BaseModel):
    organization: str
    email: str
    role: Role
    has_account: bool
