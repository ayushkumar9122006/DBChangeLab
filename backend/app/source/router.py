"""Repositories, GitHub App installations and source scan results."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status
from sqlalchemy import select

from app.audit.service import Outcome, record, record_detached
from app.auth.permissions import Permission
from app.core.db import set_tenant_context
from app.core.deps import DatabaseDep, DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import InvalidInput, NotFound, PermissionDenied, ServiceUnavailable
from app.core.pagination import Page, PageParams, page_params
from app.jobs import service as jobs
from app.jobs.models import JobKind
from app.jobs.router import DispatcherDep
from app.jobs.schemas import JobOut
from app.organizations.deps import OrgContext, require_permission, require_permission_detached
from app.projects.service import get_project
from app.source import executor, service, tokens, webhooks
from app.source.github import (
    GithubClient,
    GithubError,
    check_state,
    make_state,
    validate_ref,
)
from app.source.models import SourceRepository, SourceScan
from app.source.providers import parse_repository
from app.source.schemas import (
    ComponentOut,
    FactOut,
    FileOut,
    GithubStatusOut,
    InstallationLinkIn,
    InstallationOut,
    InstallationRepoOut,
    InstallStartOut,
    RepositoryCreate,
    RepositoryOut,
    RepositoryUpdate,
    ScanDetailOut,
    ScanOut,
    ScanRequest,
    TargetSummaryOut,
    TokenIn,
    WebhookResultOut,
    WebhookSecretOut,
)
from app.vault.deps import VaultDep

router = APIRouter(tags=["source"])
ORG = "/organizations/{org_id}"
PROJECT = ORG + "/projects/{project_id}"
REPO = PROJECT + "/repositories/{repository_id}"
SCAN = PROJECT + "/scans/{scan_id}"

ReadSource = Annotated[OrgContext, Depends(require_permission(Permission.SOURCE_READ))]
ManageRepos = Annotated[OrgContext, Depends(require_permission(Permission.REPOSITORY_MANAGE))]
ManageReposDetached = Annotated[
    OrgContext, Depends(require_permission_detached(Permission.REPOSITORY_MANAGE))
]
ScanSourceDetached = Annotated[
    OrgContext, Depends(require_permission_detached(Permission.SOURCE_SCAN))
]
ReadGithub = Annotated[OrgContext, Depends(require_permission(Permission.SOURCE_READ))]
ManageGithubDetached = Annotated[
    OrgContext, Depends(require_permission_detached(Permission.GITHUB_MANAGE))
]
ManageGithub = Annotated[OrgContext, Depends(require_permission(Permission.GITHUB_MANAGE))]


def get_github(settings: SettingsDep) -> GithubClient:
    return executor.github_client_factory(settings)


GithubDep = Annotated[GithubClient, Depends(get_github)]


def _github_failure(exc: GithubError) -> Exception:
    if exc.category in ("not_found", "access_denied"):
        return InvalidInput(exc.message)
    if exc.category == "configuration_error":
        return ServiceUnavailable(exc.message)
    return ServiceUnavailable(exc.message)


def _not_public(client: GithubClient, name: str) -> InvalidInput:
    if client.label == "GitHub":
        hint = " Private repositories need a GitHub App installation."
    else:
        hint = " A private repository needs an access token."
    return InvalidInput(f"{name} is not a public {client.label} repository.{hint}")


# -- GitHub App -----------------------------------------------------------------------------
@router.get(ORG + "/github", response_model=GithubStatusOut)
async def github_status(ctx: ReadGithub, settings: SettingsDep) -> GithubStatusOut:
    return GithubStatusOut(
        app_configured=settings.github_app_configured,
        app_slug=settings.github_app_slug if settings.github_app_configured else None,
    )


@router.post(ORG + "/github/install", response_model=InstallStartOut)
async def start_install(
    ctx: ManageGithub, settings: SettingsDep, github: GithubDep
) -> InstallStartOut:
    """URL of GitHub's installation page. GitHub returns to the app's setup URL with
    ``installation_id``, ``code`` and ``state``; post those to ``/github/installations``."""
    if not settings.github_app_configured:
        raise ServiceUnavailable("The GitHub App is not configured on this server.")
    state = make_state(settings, ctx.organization.id, ctx.principal.user.id)
    return InstallStartOut(url=github.install_url(state))


@router.post(ORG + "/github/installations", response_model=InstallationOut, status_code=201)
async def link_installation(
    ctx: ManageGithubDetached,
    body: InstallationLinkIn,
    database: DatabaseDep,
    settings: SettingsDep,
    github: GithubDep,
    meta: RequestMetaDep,
) -> InstallationOut:
    """Link an installation after verifying (1) the signed state was issued to this user
    for this organization and (2) the user's GitHub authorization can see the installation."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    if not settings.github_app_configured:
        raise ServiceUnavailable("The GitHub App is not configured on this server.")
    if not check_state(settings, body.state, org_id, user_id):
        raise InvalidInput("The installation request expired or was not started here.")
    try:
        allowed = await github.user_can_access_installation(body.code, body.installation_id)
        details = await github.installation(body.installation_id) if allowed else {}
    except GithubError as exc:
        raise _github_failure(exc) from exc
    if not allowed:
        await record_detached(
            database, "github.installation.link", outcome=Outcome.DENIED, meta=meta, org_id=org_id,
            actor_user_id=user_id, details={"installation_id": body.installation_id},
        )  # fmt: skip
        raise PermissionDenied("Your GitHub account cannot access this installation.")
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        inst = await service.upsert_installation(db, org_id, user_id, details)
        await record(
            db, "github.installation.link", meta=meta, org_id=org_id, actor_user_id=user_id,
            resource_type="github_installation", resource_id=inst.id,
            details={"installation_id": inst.installation_id, "account": inst.account_login},
        )  # fmt: skip
        return InstallationOut.model_validate(inst)


@router.get(ORG + "/github/installations", response_model=list[InstallationOut])
async def list_installations(ctx: ReadGithub, db: DbSession) -> list[InstallationOut]:
    rows = await service.list_installations(db, ctx.organization.id)
    return [InstallationOut.model_validate(r) for r in rows]


@router.get(
    ORG + "/github/installations/{installation_id}/repositories",
    response_model=list[InstallationRepoOut],
)
async def installation_repositories(
    installation_id: uuid.UUID,
    ctx: Annotated[OrgContext, Depends(require_permission_detached(Permission.REPOSITORY_MANAGE))],
    database: DatabaseDep,
    github: GithubDep,
) -> list[InstallationRepoOut]:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=ctx.principal.user.id, org_id=ctx.organization.id)
        inst = await service.get_installation(db, ctx.organization.id, installation_id)
        github_id = inst.installation_id
    try:
        repos = await github.installation_repositories(github_id)
    except GithubError as exc:
        raise _github_failure(exc) from exc
    return [
        InstallationRepoOut(full_name=r["full_name"], private=bool(r["private"]),
                            default_branch=str(r.get("default_branch") or "main"))
        for r in repos
    ]  # fmt: skip


@router.delete(ORG + "/github/installations/{installation_id}", status_code=204)
async def unlink_installation(
    installation_id: uuid.UUID, ctx: ManageGithub, db: DbSession, meta: RequestMetaDep
) -> Response:
    """Unlink the installation from this organization. Repositories using it stay
    registered but cannot be scanned until relinked. (Uninstalling the app itself is
    done on GitHub.)"""
    inst = await service.get_installation(db, ctx.organization.id, installation_id)
    await db.delete(inst)
    await record(
        db, "github.installation.unlink", meta=meta, org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id, resource_type="github_installation",
        resource_id=installation_id, details={"installation_id": inst.installation_id},
    )  # fmt: skip
    return Response(status_code=204)


# -- repositories ---------------------------------------------------------------------------
@router.get(PROJECT + "/repositories", response_model=list[RepositoryOut])
async def list_repositories(
    project_id: uuid.UUID, ctx: ReadSource, db: DbSession, settings: SettingsDep
) -> list[RepositoryOut]:
    await get_project(db, ctx.organization.id, project_id)
    rows = await service.list_repositories(db, ctx.organization.id, project_id)
    return [service.repository_out(settings, r) for r in rows]


@router.post(PROJECT + "/repositories", response_model=RepositoryOut, status_code=201)
async def add_repository(
    project_id: uuid.UUID,
    body: RepositoryCreate,
    ctx: ManageReposDetached,
    database: DatabaseDep,
    settings: SettingsDep,
    github: GithubDep,
    vault: VaultDep,
    meta: RequestMetaDep,
) -> RepositoryOut:
    """Register a repository. Its host is asked about it first: with ``access: public`` it must
    be public. A private GitHub repository needs a linked GitHub App installation that includes
    it; a private GitLab or Bitbucket repository needs an access token (``access: token``)."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    try:
        provider, owner, name = parse_repository(body.repository)
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    given = body.token.get_secret_value() if body.token else None
    if (body.access == "token") != (given is not None):
        raise InvalidInput("Give a token with access 'token', and only then.")
    if provider != "github":
        if body.access == "github_app":
            raise InvalidInput("The GitHub App reads GitHub repositories only.")
        github = executor.client_for(provider, settings)
    elif given is not None:
        raise InvalidInput("Private GitHub repositories are read through the GitHub App.")
    if given is not None:
        vault.require_configured()
    installation_github_id: int | None = None
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        await get_project(db, org_id, project_id)
        if body.access == "github_app":
            if body.installation_id is None:
                raise InvalidInput("installation_id is required for access 'github_app'.")
            inst = await service.get_installation(db, org_id, body.installation_id)
            installation_github_id = inst.installation_id
    try:
        token: str | None
        if installation_github_id is not None:
            token = await github.installation_token(installation_github_id, name)
        else:
            token = given or github.public_token()
        info = await github.repository(owner, name, token)
    except GithubError as exc:
        if body.access == "public" and exc.category in ("not_found", "access_denied"):
            raise _not_public(github, f"{owner}/{name}") from exc
        raise _github_failure(exc) from exc
    if body.access == "public" and info.private:
        # The same answer as for a missing one: the server's token must reveal nothing.
        raise _not_public(github, f"{owner}/{name}")
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        repo = await service.add_repository(
            db,
            SourceRepository(
                org_id=org_id, project_id=project_id, provider=provider, full_name=info.full_name,
                external_id=info.external_id, default_branch=info.default_branch,
                private=info.private, access=body.access,
                installation_id=body.installation_id if body.access == "github_app" else None,
                store_query_text=body.store_query_text, created_by=user_id,
            ),
        )  # fmt: skip
        if given is not None:
            await tokens.store(db, vault, repo, given)
        await record(
            db, "repository.create", meta=meta, org_id=org_id, actor_user_id=user_id,
            resource_type="source_repository", resource_id=repo.id,
            details={"full_name": repo.full_name, "access": repo.access, "private": repo.private,
                     "store_query_text": repo.store_query_text},
        )  # fmt: skip
        await db.refresh(repo)
        return service.repository_out(settings, repo)


@router.put(REPO + "/token", status_code=204)
async def replace_token(
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    body: TokenIn,
    ctx: ManageReposDetached,
    database: DatabaseDep,
    settings: SettingsDep,
    vault: VaultDep,
    meta: RequestMetaDep,
) -> Response:
    """Replace the access token of a repository that is read with one, after checking that the
    new token can read it."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        repo = await service.get_repository(db, org_id, project_id, repository_id)
        if repo.access != "token":
            raise InvalidInput("This repository is not read with a token.")
        full_name = repo.full_name
    provider, owner, name = parse_repository(full_name)
    given = body.token.get_secret_value()
    try:
        await executor.client_for(provider, settings).repository(owner, name, given)
    except GithubError as exc:
        raise _github_failure(exc) from exc
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        repo = await service.get_repository(db, org_id, project_id, repository_id)
        await tokens.store(db, vault, repo, given)
        await record(
            db, "repository.token.replace", meta=meta, org_id=org_id, actor_user_id=user_id,
            resource_type="source_repository", resource_id=repo.id,
            details={"full_name": repo.full_name},
        )  # fmt: skip
    return Response(status_code=204)


@router.get(REPO, response_model=RepositoryOut)
async def get_repository(
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    ctx: ReadSource,
    db: DbSession,
    settings: SettingsDep,
) -> RepositoryOut:
    repo = await service.get_repository(db, ctx.organization.id, project_id, repository_id)
    return service.repository_out(settings, repo)


@router.patch(REPO, response_model=RepositoryOut)
async def update_repository(
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    body: RepositoryUpdate,
    ctx: ManageRepos,
    db: DbSession,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> RepositoryOut:
    repo = await service.get_repository(db, ctx.organization.id, project_id, repository_id)
    changes = body.model_dump(exclude_none=True)
    if "default_branch" in changes:
        try:
            validate_ref(changes["default_branch"])
        except ValueError as exc:
            raise InvalidInput(str(exc)) from exc
    for key, value in changes.items():
        setattr(repo, key, value)
    await record(
        db, "repository.update", meta=meta, org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id, resource_type="source_repository",
        resource_id=repo.id, details=changes,
    )  # fmt: skip
    await db.flush()
    await db.refresh(repo)
    return service.repository_out(settings, repo)


@router.delete(REPO, status_code=204)
async def delete_repository(
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    ctx: ManageRepos,
    db: DbSession,
    meta: RequestMetaDep,
) -> Response:
    """Remove the repository and every stored scan of it."""
    repo = await service.get_repository(db, ctx.organization.id, project_id, repository_id)
    await service.delete_repository(db, repo)
    await record(
        db, "repository.delete", meta=meta, org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id, resource_type="source_repository",
        resource_id=repository_id, details={"full_name": repo.full_name},
    )  # fmt: skip
    return Response(status_code=204)


# -- push webhooks --------------------------------------------------------------------------
@router.post(REPO + "/webhook", response_model=WebhookSecretOut)
async def create_webhook(
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    ctx: ManageRepos,
    db: DbSession,
    vault: VaultDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> WebhookSecretOut:
    """Make the secret for a push webhook, replacing any earlier one. Enter the address and the
    secret in the repository's webhook settings, with push events sent as JSON."""
    repo = await service.get_repository(db, ctx.organization.id, project_id, repository_id)
    secret = await webhooks.set_secret(db, vault, repo)
    await record(
        db, "repository.webhook.create", meta=meta, org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id, resource_type="source_repository",
        resource_id=repo.id, details={"full_name": repo.full_name},
    )  # fmt: skip
    base = (settings.public_url or "").rstrip("/")
    path = f"/api/v1/webhooks/push/{ctx.organization.id}/{repo.id}"
    return WebhookSecretOut(url=base + path, secret=secret)


@router.delete(REPO + "/webhook", status_code=204)
async def delete_webhook(
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    ctx: ManageRepos,
    db: DbSession,
    meta: RequestMetaDep,
) -> Response:
    repo = await service.get_repository(db, ctx.organization.id, project_id, repository_id)
    repo.webhook_key_id = repo.webhook_ciphertext = None
    await record(
        db, "repository.webhook.delete", meta=meta, org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id, resource_type="source_repository",
        resource_id=repo.id, details={"full_name": repo.full_name},
    )  # fmt: skip
    return Response(status_code=204)


@router.post("/webhooks/push/{org}/{repository_id}", response_model=WebhookResultOut)
async def receive_push(
    org: uuid.UUID,
    repository_id: uuid.UUID,
    request: Request,
    database: DatabaseDep,
    vault: VaultDep,
    dispatcher: DispatcherDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
) -> WebhookResultOut:
    """Called by GitHub, GitLab or Bitbucket, not by people. A push to the default branch starts
    a scan. The sender is checked with the repository's webhook secret."""
    await limiter.hit(f"push-webhook:{repository_id}", 120, 60)
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > webhooks.MAX_BODY:
            raise InvalidInput("The event is too large.")
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org)
        repo = await db.scalar(
            select(SourceRepository).where(
                SourceRepository.id == repository_id, SourceRepository.org_id == org
            )
        )
        secret = await webhooks.read_secret(db, vault, repo) if repo else None
        if repo is None or secret is None:
            raise NotFound("No such webhook.")
        if not webhooks.authentic(repo.provider, secret, request.headers, body):
            raise NotFound("No such webhook.")
        repo.webhook_received_at = datetime.now(UTC)
        if repo.default_branch not in webhooks.pushed_branches(
            repo.provider, request.headers, body
        ):
            return WebhookResultOut(scan="not_needed")
        await limiter.hit(f"source-scan:org:{org}", settings.source_scan_rate_per_hour, 3600)
        job, created = await jobs.create_job(
            db, org_id=org, project_id=repo.project_id, kind=JobKind.SOURCE_SCAN.value,
            resource_type="source_repository", resource_id=repo.id,
            params={"ref": None, "trigger": "push"}, created_by=None,
            max_attempts=settings.source_scan_max_attempts,
        )  # fmt: skip
        if created:
            await record(
                db, "source.scan.request", org_id=org, resource_type="source_repository",
                resource_id=repo.id, details={"job_id": str(job.id), "trigger": "push"},
            )  # fmt: skip
        job_id = job.id
    if created:
        dispatcher.enqueue(job_id, org)
    return WebhookResultOut(scan="started" if created else "already_running")


# -- scans ----------------------------------------------------------------------------------
@router.post(REPO + "/scans", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def start_scan(
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    ctx: ScanSourceDetached,
    database: DatabaseDep,
    dispatcher: DispatcherDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
    body: Annotated[ScanRequest | None, Body()] = None,
) -> JobOut:
    """Start a background job that fetches the repository at ``ref`` (default branch if
    omitted), analyses it and stores the results. An active scan of the same repository is
    returned instead of starting another one."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    ref = (body or ScanRequest()).ref
    if ref is not None:
        try:
            validate_ref(ref)
        except ValueError as exc:
            raise InvalidInput(str(exc)) from exc
    await limiter.hit(f"source-scan:org:{org_id}", settings.source_scan_rate_per_hour, 3600)
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        repo = await service.get_repository(db, org_id, project_id, repository_id)
        job, created = await jobs.create_job(
            db, org_id=org_id, project_id=project_id, kind=JobKind.SOURCE_SCAN.value,
            resource_type="source_repository", resource_id=repo.id, params={"ref": ref},
            created_by=user_id, max_attempts=settings.source_scan_max_attempts,
        )  # fmt: skip
        if created:
            await record(
                db, "source.scan.request", meta=meta, org_id=org_id, actor_user_id=user_id,
                resource_type="source_repository", resource_id=repo.id,
                details={"job_id": str(job.id), "ref": ref},
            )  # fmt: skip
        out = JobOut.model_validate(job)
    if created:
        # Only after the job row is committed, so the worker always finds it.
        dispatcher.enqueue(job.id, org_id)
    return out


@router.get(REPO + "/scans", response_model=Page[ScanOut])
async def list_scans(
    project_id: uuid.UUID,
    repository_id: uuid.UUID,
    ctx: ReadSource,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[ScanOut]:
    repo = await service.get_repository(db, ctx.organization.id, project_id, repository_id)
    items, cursor = await service.list_scans(
        db, ctx.organization.id, repo.id, limit=page.limit, cursor=page.cursor
    )
    return Page[ScanOut](items=[ScanOut.model_validate(s) for s in items], next_cursor=cursor)


async def _scan(
    db: DbSession, ctx: OrgContext, project_id: uuid.UUID, scan_id: uuid.UUID
) -> tuple[SourceScan, SourceRepository]:
    scan = await service.get_scan(db, ctx.organization.id, project_id, scan_id)
    repo = await db.get(SourceRepository, scan.repository_id)
    if repo is None:
        raise NotFound("Scan not found.")
    return scan, repo


@router.get(SCAN, response_model=ScanDetailOut)
async def get_scan(
    project_id: uuid.UUID, scan_id: uuid.UUID, ctx: ReadSource, db: DbSession
) -> ScanDetailOut:
    scan, _ = await _scan(db, ctx, project_id, scan_id)
    return ScanDetailOut.model_validate(scan)


@router.get(SCAN + "/components", response_model=Page[ComponentOut])
async def list_components(
    project_id: uuid.UUID,
    scan_id: uuid.UUID,
    ctx: ReadSource,
    db: DbSession,
    settings: SettingsDep,
    page: Annotated[PageParams, Depends(page_params)],
    kind: Annotated[
        Literal["endpoint", "job", "orm_model", "connection", "migration"] | None, Query()
    ] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> Page[ComponentOut]:
    scan, repo = await _scan(db, ctx, project_id, scan_id)
    items, cursor = await service.list_components(
        db, settings, scan, repo.full_name, kind=kind, query=q, limit=page.limit, cursor=page.cursor
    )
    return Page[ComponentOut](items=items, next_cursor=cursor)


@router.get(SCAN + "/facts", response_model=Page[FactOut])
async def list_facts(
    project_id: uuid.UUID,
    scan_id: uuid.UUID,
    ctx: ReadSource,
    db: DbSession,
    settings: SettingsDep,
    page: Annotated[PageParams, Depends(page_params)],
    target: Annotated[str | None, Query(max_length=500)] = None,
    target_kind: Annotated[
        Literal["table", "collection", "key_pattern", "model"] | None, Query()
    ] = None,
    operation: Annotated[
        Literal["read", "write", "delete", "ddl", "maps", "unknown"] | None, Query()
    ] = None,
    certainty: Annotated[Literal["exact", "inferred", "uncertain"] | None, Query()] = None,
    component_id: Annotated[uuid.UUID | None, Query()] = None,
    path: Annotated[str | None, Query(max_length=1000)] = None,
) -> Page[FactOut]:
    scan, repo = await _scan(db, ctx, project_id, scan_id)
    items, cursor = await service.list_facts(
        db, settings, scan, repo.full_name, target=target, target_kind=target_kind,
        operation=operation, certainty=certainty, component_id=component_id, path=path,
        limit=page.limit, cursor=page.cursor,
    )  # fmt: skip
    return Page[FactOut](items=items, next_cursor=cursor)


@router.get(SCAN + "/targets", response_model=list[TargetSummaryOut])
async def list_targets(
    project_id: uuid.UUID, scan_id: uuid.UUID, ctx: ReadSource, db: DbSession
) -> list[TargetSummaryOut]:
    """Every table, collection, key pattern or unresolved model the code refers to."""
    scan, _ = await _scan(db, ctx, project_id, scan_id)
    return await service.target_summary(db, scan)


@router.get(SCAN + "/files", response_model=list[FileOut])
async def list_files(
    project_id: uuid.UUID,
    scan_id: uuid.UUID,
    ctx: ReadSource,
    db: DbSession,
    status_filter: Annotated[str | None, Query(alias="status", max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[FileOut]:
    scan, _ = await _scan(db, ctx, project_id, scan_id)
    rows = await service.list_files(db, scan, status=status_filter, limit=limit, offset=offset)
    return [FileOut.model_validate(r) for r in rows]
