"""Invitations to an organization, by email or by a link the inviter passes on.

The token is ``<organization id>.<secret>``: the id only selects the tenant whose rows
row-level security lets the lookup see; the secret is what gives access.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.permissions import Role
from app.auth.service import _now
from app.core.config import Settings
from app.core.db import set_tenant_context
from app.core.errors import BadRequest, Conflict, NotFound, PermissionDenied
from app.core.security import hash_token, new_token
from app.organizations.models import Invitation, Membership, Organization
from app.organizations.service import _check_role_change_allowed

INVALID = "This invitation is invalid, was already used, or has expired."


async def invite(
    db: AsyncSession,
    settings: Settings,
    *,
    org_id: uuid.UUID,
    email: str,
    role: Role,
    actor: User,
    actor_role: Role,
) -> tuple[Invitation, str]:
    """Create an invitation; an earlier one to the same address stops working."""
    _check_role_change_allowed(actor_role, None, role)
    member = await db.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(Membership.org_id == org_id, User.email == email)
    )
    if member is not None:
        raise Conflict("User is already a member of this organization.")
    await db.execute(
        delete(Invitation).where(
            Invitation.org_id == org_id,
            Invitation.email == email,
            Invitation.accepted_at.is_(None),
        )
    )
    token = f"{org_id.hex}.{new_token()}"
    invitation = Invitation(
        org_id=org_id,
        email=email,
        role=role.value,
        token_hash=hash_token(token),
        invited_by=actor.id,
        expires_at=_now() + timedelta(days=settings.invitation_ttl_days),
    )
    db.add(invitation)
    await db.flush()
    # In the fragment, so the token never reaches a server log or a Referer header.
    return invitation, f"{(settings.public_url or '').rstrip('/')}/invitation#token={token}"


async def list_pending(db: AsyncSession, org_id: uuid.UUID) -> list[Invitation]:
    rows = await db.scalars(
        select(Invitation)
        .where(
            Invitation.org_id == org_id,
            Invitation.accepted_at.is_(None),
            Invitation.expires_at > _now(),
        )
        .order_by(Invitation.email)
    )
    return list(rows)


async def revoke(
    db: AsyncSession, org_id: uuid.UUID, invitation_id: uuid.UUID, actor_role: Role
) -> Invitation:
    invitation = await db.scalar(
        select(Invitation).where(
            Invitation.id == invitation_id,
            Invitation.org_id == org_id,
            Invitation.accepted_at.is_(None),
        )
    )
    if invitation is None:
        raise NotFound("Invitation not found.")
    _check_role_change_allowed(actor_role, Role(invitation.role), None)
    await db.delete(invitation)
    await db.flush()
    return invitation


async def find(db: AsyncSession, token: str) -> tuple[Invitation, Organization]:
    """The open invitation behind a token. Leaves its organization as the tenant context."""
    try:
        org_id = uuid.UUID(hex=token.partition(".")[0])
    except ValueError:
        raise BadRequest(INVALID) from None
    await set_tenant_context(db, org_id=org_id)
    row = (
        await db.execute(
            select(Invitation, Organization)
            .join(Organization, Organization.id == Invitation.org_id)
            .where(Invitation.org_id == org_id, Invitation.token_hash == hash_token(token))
            .with_for_update(of=Invitation)
        )
    ).first()
    if row is None or row[0].accepted_at is not None or row[0].expires_at <= _now():
        raise BadRequest(INVALID)
    return row[0], row[1]


async def accept(db: AsyncSession, token: str, user: User) -> tuple[Invitation, Organization]:
    invitation, org = await find(db, token)
    if invitation.email != user.email:
        raise PermissionDenied("This invitation was sent to another email address.")
    member = await db.scalar(
        select(Membership.id).where(Membership.org_id == org.id, Membership.user_id == user.id)
    )
    if member is None:  # an administrator may have added them meanwhile: keep that role
        db.add(Membership(org_id=org.id, user_id=user.id, role=invitation.role))
    invitation.accepted_at = _now()
    await db.flush()
    return invitation, org
