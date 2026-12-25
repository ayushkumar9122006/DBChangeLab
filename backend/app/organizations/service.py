from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.permissions import ROLE_PERMISSIONS, Role
from app.core.db import set_tenant_context
from app.core.errors import BadRequest, Conflict, NotFound, PermissionDenied
from app.core.ids import uuid7
from app.core.quotas import enforce_quota
from app.core.text import slug_with_suffix, slugify
from app.organizations.models import Membership, Organization
from app.organizations.schemas import MemberOut, MyOrganizationOut, OrganizationOut


async def list_my_organizations(db: AsyncSession, user_id: uuid.UUID) -> list[MyOrganizationOut]:
    rows = await db.execute(
        select(Organization, Membership.role)
        .join(Membership, Membership.org_id == Organization.id)
        .where(Membership.user_id == user_id)
        .order_by(Organization.name)
    )
    result = []
    for org, role in rows:
        r = Role(role)
        result.append(
            MyOrganizationOut(
                **OrganizationOut.model_validate(org).model_dump(),
                role=r,
                permissions=sorted(ROLE_PERMISSIONS[r]),
            )
        )
    return result


async def create_organization(
    db: AsyncSession, *, name: str, slug: str | None, owner: User
) -> Organization:
    org_id = uuid7()
    # The new organization becomes the tenant context so RLS permits the inserts.
    await set_tenant_context(db, user_id=owner.id, org_id=org_id)
    await enforce_quota(
        db, "quota_organizations_per_user", owner.id, Organization.id,
        Organization.created_by == owner.id,
    )  # fmt: skip
    explicit = slug is not None
    candidate = slug or slugify(name)
    for _attempt in range(5):
        org = Organization(id=org_id, name=name, slug=candidate, created_by=owner.id)
        try:
            async with db.begin_nested():
                db.add(org)
                await db.flush()
            break
        except IntegrityError as exc:
            if explicit:
                raise Conflict(f"Organization slug '{candidate}' is already taken.") from exc
            candidate = slug_with_suffix(slugify(name))
    else:  # pragma: no cover - astronomically unlikely
        raise Conflict("Could not allocate a unique organization slug.")
    db.add(Membership(org_id=org.id, user_id=owner.id, role=Role.OWNER.value))
    await db.flush()
    return org


async def list_members(db: AsyncSession, org_id: uuid.UUID) -> list[MemberOut]:
    rows = await db.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.org_id == org_id)
        .order_by(User.email)
    )
    return [
        MemberOut(
            id=m.id,
            user_id=u.id,
            email=u.email,
            display_name=u.display_name,
            role=Role(m.role),
            created_at=m.created_at,
        )
        for m, u in rows
    ]


async def _get_membership(
    db: AsyncSession, org_id: uuid.UUID, membership_id: uuid.UUID
) -> Membership:
    membership = await db.scalar(
        select(Membership).where(Membership.id == membership_id, Membership.org_id == org_id)
    )
    if membership is None:
        raise NotFound("Member not found.")
    return membership


async def _owner_count(db: AsyncSession, org_id: uuid.UUID) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(Membership)
        .where(Membership.org_id == org_id, Membership.role == Role.OWNER.value)
    )
    return int(count or 0)


def _check_role_change_allowed(actor_role: Role, current: Role | None, new: Role | None) -> None:
    """Only owners may grant, change or revoke the owner role."""
    touches_owner = Role.OWNER in (current, new)
    if touches_owner and actor_role is not Role.OWNER:
        raise PermissionDenied("Only owners can grant, change or revoke the owner role.")


async def add_member(
    db: AsyncSession, *, org_id: uuid.UUID, email: str, role: Role, actor_role: Role
) -> MemberOut:
    _check_role_change_allowed(actor_role, None, role)
    user = await db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
    if user is None:
        raise NotFound("No active account exists with this email address.")
    membership = Membership(org_id=org_id, user_id=user.id, role=role.value)
    try:
        async with db.begin_nested():
            db.add(membership)
            await db.flush()
    except IntegrityError as exc:
        raise Conflict("User is already a member of this organization.") from exc
    return MemberOut(
        id=membership.id,
        user_id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=role,
        created_at=membership.created_at,
    )


async def change_member_role(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    membership_id: uuid.UUID,
    role: Role,
    actor_role: Role,
) -> Membership:
    membership = await _get_membership(db, org_id, membership_id)
    current = Role(membership.role)
    _check_role_change_allowed(actor_role, current, role)
    if current is Role.OWNER and role is not Role.OWNER and await _owner_count(db, org_id) <= 1:
        raise BadRequest("An organization must keep at least one owner.")
    membership.role = role.value
    await db.flush()
    return membership


async def remove_member(
    db: AsyncSession, *, org_id: uuid.UUID, membership_id: uuid.UUID, actor_role: Role
) -> Membership:
    membership = await _get_membership(db, org_id, membership_id)
    current = Role(membership.role)
    _check_role_change_allowed(actor_role, current, None)
    if current is Role.OWNER and await _owner_count(db, org_id) <= 1:
        raise BadRequest("An organization must keep at least one owner.")
    await db.delete(membership)
    await db.flush()
    return membership
