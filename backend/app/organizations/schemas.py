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
    name: Name


class OrganizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    created_at: datetime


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
