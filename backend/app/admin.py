"""Operator commands: ``python -m app.admin <command>``.

They use the same database role as the application, so row-level security stays in force;
organizations are enumerated through their members.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from getpass import getpass

from redis.asyncio import Redis
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import record
from app.auth import account
from app.auth import service as auth_service
from app.auth.models import User
from app.auth.schemas import RegisterRequest
from app.core.config import Settings, get_settings
from app.core.db import Database, set_tenant_context
from app.jobs.dispatch import CeleryDispatcher, JobDispatcher
from app.jobs.models import BackgroundJob, JobStatus
from app.jobs.service import utcnow
from app.models import load_all_models
from app.observability.logging import configure_logging, get_logger
from app.observability.metrics import QUEUE
from app.organizations.models import Membership
from app.vault.service import vault_from_settings

log = get_logger(__name__)


async def organization_ids(database: Database) -> AsyncIterator[uuid.UUID]:
    async with database.sessionmaker() as db, db.begin():
        users = list(await db.scalars(select(User.id)))
    seen: set[uuid.UUID] = set()
    for user_id in users:
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, user_id=user_id)
            found = list(
                await db.scalars(select(Membership.org_id).where(Membership.user_id == user_id))
            )
        for org_id in found:
            if org_id not in seen:
                seen.add(org_id)
                yield org_id


async def create_user(database: Database, email: str, name: str, password: str) -> None:
    body = RegisterRequest(email=email, password=password, display_name=name)
    async with database.sessionmaker() as db, db.begin():
        user = await auth_service.register_user(
            db, email=body.email, password=body.password, display_name=body.display_name
        )
        user.email_verified_at = utcnow()  # the operator vouches for the address


async def rewrap_keys(database: Database, settings: Settings) -> int:
    vault = vault_from_settings(settings)
    changed = 0
    async for org_id in organization_ids(database):
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, org_id=org_id)
            changed += await vault.rewrap(db, org_id)
    if vault.keys is not None:
        async with database.sessionmaker() as db, db.begin():
            changed += await account.rewrap_mfa(db, vault.keys)
    return changed


async def _user(db: AsyncSession, email: str) -> User:
    user = await db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        raise SystemExit(f"no account {email}")
    return user


async def reset_link(database: Database, settings: Settings, email: str) -> str:
    async with database.sessionmaker() as db, db.begin():
        return await account.create_reset(db, await _user(db, email), settings)


async def disable_mfa(database: Database, email: str) -> None:
    """For someone who lost both their device and their recovery codes."""
    async with database.sessionmaker() as db, db.begin():
        user = await _user(db, email)
        await account.disable_mfa(db, user)
        await record(
            db, "auth.mfa_disable", resource_type="user", resource_id=user.id,
            details={"by": "operator"},
        )  # fmt: skip


async def verify_email(database: Database, email: str) -> None:
    """The operator vouches for the address, for example where no email can be sent."""
    async with database.sessionmaker() as db, db.begin():
        user = await _user(db, email)
        user.email_verified_at = user.email_verified_at or utcnow()
        await record(
            db, "auth.email_verified", resource_type="user", resource_id=user.id,
            details={"by": "operator"},
        )  # fmt: skip


async def requeue_stalled(database: Database, settings: Settings, dispatcher: JobDispatcher) -> int:
    """Send lost jobs to the queue again. Job state is in the database, so a lost or emptied
    broker would otherwise leave them queued or running for ever. Claiming a job is atomic,
    so a duplicate message is harmless."""
    now = utcnow()
    never_started = now - timedelta(minutes=5)
    # A queued retry may legitimately be waiting this long.
    awaiting_retry = now - timedelta(seconds=settings.source_scan_max_retry_delay_s + 300)
    silent = now - timedelta(seconds=settings.job_stale_after_s)
    stalled = or_(
        and_(
            BackgroundJob.status == JobStatus.QUEUED.value,
            BackgroundJob.attempts == 0,
            BackgroundJob.updated_at < never_started,
        ),
        and_(
            BackgroundJob.status == JobStatus.QUEUED.value,
            BackgroundJob.updated_at < awaiting_retry,
        ),
        and_(
            BackgroundJob.status == JobStatus.RUNNING.value,
            BackgroundJob.heartbeat_at < silent,
        ),
    )
    sent = 0
    async for org_id in organization_ids(database):
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, org_id=org_id)
            ids = list(
                await db.scalars(
                    select(BackgroundJob.id).where(BackgroundJob.org_id == org_id, stalled)
                )
            )
        for job_id in ids:
            dispatcher.enqueue(job_id, org_id)
            sent += 1
    return sent


async def _backlog(settings: Settings) -> int:
    client = Redis.from_url(settings.broker_url, socket_timeout=5)
    try:
        return int(await client.llen(QUEUE))
    finally:
        await client.aclose()


async def reap(database: Database, settings: Settings, every: int | None) -> None:
    while True:
        try:
            # With work still waiting, an old queued job is most likely just behind it.
            if await _backlog(settings) == 0:
                sent = await requeue_stalled(database, settings, CeleryDispatcher())
                if sent:
                    log.warning("stalled_jobs_requeued", count=sent)
        except Exception:
            if every is None:
                raise
            log.exception("reap_failed")
        if every is None:
            return
        await asyncio.sleep(every)


async def _main(args: argparse.Namespace) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    load_all_models()
    database = Database(settings)
    try:
        if args.command == "create-user":
            password = os.environ.get("DBCL_NEW_USER_PASSWORD") or getpass("Password: ")
            await create_user(database, args.email, args.name, password)
            print(f"created {args.email}")
        elif args.command == "reset-link":
            print(await reset_link(database, settings, args.email))
        elif args.command == "disable-mfa":
            await disable_mfa(database, args.email)
            print(f"two-factor authentication is off for {args.email}")
        elif args.command == "verify-email":
            await verify_email(database, args.email)
            print(f"{args.email} is confirmed")
        elif args.command == "rewrap-keys":
            print(f"re-wrapped {await rewrap_keys(database, settings)} data key(s)")
        else:
            await reap(database, settings, args.every)
    finally:
        await database.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.admin")
    commands = parser.add_subparsers(dest="command", required=True)
    user = commands.add_parser("create-user", help="create an account (password is prompted)")
    user.add_argument("email")
    user.add_argument("--name", default="Administrator")
    link = commands.add_parser("reset-link", help="print a single-use password reset link")
    link.add_argument("email")
    lost = commands.add_parser("disable-mfa", help="turn off two-factor for a locked-out user")
    lost.add_argument("email")
    confirmed = commands.add_parser("verify-email", help="mark an email address as confirmed")
    confirmed.add_argument("email")
    commands.add_parser("rewrap-keys", help="re-wrap encrypted keys with the current KEK")
    reaper = commands.add_parser("reap", help="requeue stalled jobs")
    reaper.add_argument("--every", type=int, help="keep running, every N seconds")
    asyncio.run(_main(parser.parse_args(argv)))


if __name__ == "__main__":
    main(sys.argv[1:])
