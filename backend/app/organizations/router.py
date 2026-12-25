from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Response, status

from app.audit.service import record
from app.auth.deps import CurrentPrincipal
from app.auth.permissions import ROLE_PERMISSIONS, Permission
from app.core.deps import DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import BadRequest
from app.core.mail import mail_configured, send_mail
from app.organizations import invitations, service
from app.organizations.deps import OrgContext, require_permission
from app.organizations.schemas import (
    InvitationCreated,
    InvitationOut,
    MemberAdd,
    MemberOut,
    MemberUpdate,
    MyOrganizationOut,
    OrganizationCreate,
    OrganizationOut,
    OrganizationUpdate,
)

router = APIRouter(prefix="/organizations", tags=["organizations"])

ReadOrg = Annotated[OrgContext, Depends(require_permission(Permission.ORG_READ))]
UpdateOrg = Annotated[OrgContext, Depends(require_permission(Permission.ORG_UPDATE))]
ReadMembers = Annotated[OrgContext, Depends(require_permission(Permission.MEMBERS_READ))]
ManageMembers = Annotated[OrgContext, Depends(require_permission(Permission.MEMBERS_MANAGE))]


def _my_org(ctx: OrgContext) -> MyOrganizationOut:
    return MyOrganizationOut(
        **OrganizationOut.model_validate(ctx.organization).model_dump(),
        role=ctx.role,
        permissions=sorted(ROLE_PERMISSIONS[ctx.role]),
    )


@router.get("", response_model=list[MyOrganizationOut])
async def list_organizations(principal: CurrentPrincipal, db: DbSession) -> list[MyOrganizationOut]:
    """Organizations the current user is a member of, with their role and permissions."""
    return await service.list_my_organizations(db, principal.user.id)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=MyOrganizationOut)
async def create_organization(
    body: OrganizationCreate, principal: CurrentPrincipal, db: DbSession, meta: RequestMetaDep
) -> MyOrganizationOut:
    org = await service.create_organization(
        db, name=body.name, slug=body.slug, owner=principal.user
    )
    await record(
        db,
        "organization.create",
        meta=meta,
        org_id=org.id,
        actor_user_id=principal.user.id,
        resource_type="organization",
        resource_id=org.id,
        details={"slug": org.slug},
    )
    orgs = await service.list_my_organizations(db, principal.user.id)
    return next(o for o in orgs if o.id == org.id)


@router.get("/{org_id}", response_model=MyOrganizationOut)
async def get_organization(ctx: ReadOrg) -> MyOrganizationOut:
    return _my_org(ctx)


@router.patch("/{org_id}", response_model=MyOrganizationOut)
async def update_organization(
    body: OrganizationUpdate, ctx: UpdateOrg, db: DbSession, meta: RequestMetaDep
) -> MyOrganizationOut:
    changes: dict[str, dict[str, str | bool]] = {}
    if body.name is not None:
        changes["name"] = {"from": ctx.organization.name, "to": body.name}
        ctx.organization.name = body.name
    if body.require_mfa is not None:
        if body.require_mfa and ctx.principal.user.totp_enabled_at is None:
            raise BadRequest("Turn on two-factor authentication for your own account first.")
        changes["require_mfa"] = {"from": ctx.organization.require_mfa, "to": body.require_mfa}
        ctx.organization.require_mfa = body.require_mfa
    await db.flush()
    await db.refresh(ctx.organization)
    await record(
        db,
        "organization.update",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="organization",
        resource_id=ctx.organization.id,
        details=changes,
    )
    return _my_org(ctx)


@router.get("/{org_id}/members", response_model=list[MemberOut])
async def list_members(ctx: ReadMembers, db: DbSession) -> list[MemberOut]:
    return await service.list_members(db, ctx.organization.id)


@router.post("/{org_id}/members", status_code=status.HTTP_201_CREATED, response_model=MemberOut)
async def add_member(
    body: MemberAdd, ctx: ManageMembers, db: DbSession, meta: RequestMetaDep
) -> MemberOut:
    member = await service.add_member(
        db, org_id=ctx.organization.id, email=body.email, role=body.role, actor_role=ctx.role
    )
    await record(
        db,
        "member.add",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="membership",
        resource_id=member.id,
        details={"user_id": str(member.user_id), "role": member.role.value},
    )
    return member


@router.patch("/{org_id}/members/{membership_id}", response_model=list[MemberOut])
async def update_member(
    membership_id: uuid.UUID,
    body: MemberUpdate,
    ctx: ManageMembers,
    db: DbSession,
    meta: RequestMetaDep,
) -> list[MemberOut]:
    membership = await service.change_member_role(
        db,
        org_id=ctx.organization.id,
        membership_id=membership_id,
        role=body.role,
        actor_role=ctx.role,
    )
    await record(
        db,
        "member.role_change",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="membership",
        resource_id=membership.id,
        details={"role": body.role.value},
    )
    return await service.list_members(db, ctx.organization.id)


@router.delete("/{org_id}/members/{membership_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    membership_id: uuid.UUID, ctx: ManageMembers, db: DbSession, meta: RequestMetaDep
) -> Response:
    membership = await service.remove_member(
        db, org_id=ctx.organization.id, membership_id=membership_id, actor_role=ctx.role
    )
    await record(
        db,
        "member.remove",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="membership",
        resource_id=membership.id,
        details={"user_id": str(membership.user_id)},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{org_id}/invitations", response_model=list[InvitationOut])
async def list_invitations(ctx: ManageMembers, db: DbSession) -> list[InvitationOut]:
    """Invitations that can still be accepted."""
    pending = await invitations.list_pending(db, ctx.organization.id)
    return [InvitationOut.model_validate(i) for i in pending]


@router.post(
    "/{org_id}/invitations", status_code=status.HTTP_201_CREATED, response_model=InvitationCreated
)
async def create_invitation(
    body: MemberAdd,
    ctx: ManageMembers,
    background: BackgroundTasks,
    db: DbSession,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> InvitationCreated:
    """Invite someone, with or without an account. The link works once."""
    await limiter.hit(f"invite:user:{ctx.principal.user.id}", 50, 3600)
    invitation, link = await invitations.invite(
        db,
        settings,
        org_id=ctx.organization.id,
        email=body.email,
        role=body.role,
        actor=ctx.principal.user,
        actor_role=ctx.role,
    )
    await record(
        db,
        "invitation.create",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="invitation",
        resource_id=invitation.id,
        details={"role": body.role.value},
    )
    out = InvitationCreated.model_validate(invitation)
    if mail_configured(settings):
        # No free text from the inviter in the message: it would let anyone send any content.
        background.add_task(
            send_mail,
            settings,
            invitation.email,
            "You are invited to DBChangeLab",
            f"You are invited to join an organization on DBChangeLab.\n\n{link}\n\n"
            f"The link works once, for {settings.invitation_ttl_days} days. "
            "If you do not expect it, ignore this message.\n",
        )
    else:
        out.link = link
    return out


@router.delete("/{org_id}/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invitation(
    invitation_id: uuid.UUID, ctx: ManageMembers, db: DbSession, meta: RequestMetaDep
) -> None:
    invitation = await invitations.revoke(db, ctx.organization.id, invitation_id, ctx.role)
    await record(
        db,
        "invitation.revoke",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="invitation",
        resource_id=invitation.id,
    )
