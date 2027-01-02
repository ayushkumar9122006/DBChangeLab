"""Drift alerts: a webhook and an email when a scheduled snapshot finds a change.

A webhook address is often a secret itself (a chat service's incoming hook), so it is stored
encrypted. It is chosen by a user and called by the server, so by default only public addresses
over HTTPS are called, and the connection goes to the address that was checked.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.connections.models import DatabaseConnection
from app.core.config import Settings
from app.core.db import Database, set_tenant_context
from app.core.errors import InvalidInput
from app.core.mail import mail_configured, send_mail
from app.jobs.service import utcnow
from app.observability.logging import get_logger
from app.organizations.models import Membership
from app.snapshots.models import SchemaSnapshot, SnapshotSchedule
from app.snapshots.service import diff_snapshots
from app.vault.service import SealedSecret, Vault

log = get_logger(__name__)
ATTEMPTS = 3
TIMEOUT_S = 10.0


class AlertRefused(Exception):
    """The address may not be called; the message is safe to show."""


def webhook_record(connection_id: uuid.UUID) -> uuid.UUID:
    """The identity the encrypted address is bound to, distinct from the connection's own."""
    return uuid.uuid5(connection_id, "alert-webhook")


def check_url(url: str, settings: Settings) -> str:
    """The host of an acceptable webhook address; raises InvalidInput."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise InvalidInput("The webhook address is not a valid URL.") from exc
    allowed = ("https", "http") if settings.alert_webhook_allow_private else ("https",)
    if parts.scheme not in allowed or not parts.hostname or parts.username or port == 0:
        raise InvalidInput("The webhook address must be an https:// URL without a user name.")
    return parts.hostname


def _addresses(host: str, port: int, allow_private: bool) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise AlertRefused("the host name could not be resolved") from exc
    found = []
    for info in infos:
        address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        # Link-local is refused always: cloud metadata services live there.
        if address.is_link_local or address.is_multicast or address.is_unspecified:
            raise AlertRefused("the host has an address that may not be called")
        if not allow_private and not address.is_global:
            raise AlertRefused("the host has a private address")
        found.append(str(address))
    return found


async def post(url: str, payload: dict[str, Any], settings: Settings) -> str | None:
    """Deliver once, trying a few times; returns why it failed, or None."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    error = "not delivered"
    for attempt in range(ATTEMPTS):
        if attempt:
            await asyncio.sleep(attempt * settings.alert_retry_base_s)
        try:
            addresses = await asyncio.to_thread(
                _addresses, host, port, settings.alert_webhook_allow_private
            )
            default = 443 if parts.scheme == "https" else 80
            async with httpx.AsyncClient(
                timeout=TIMEOUT_S, follow_redirects=False, trust_env=False
            ) as client:
                for position, address in enumerate(addresses, 1):
                    try:
                        # Connect to a checked address; TLS still verifies the host name.
                        response = await client.post(
                            httpx.URL(url).copy_with(host=address),
                            json=payload,
                            headers={"host": host if port == default else f"{host}:{port}"},
                            extensions={"sni_hostname": host},
                        )
                        break
                    except (httpx.ConnectError, httpx.ConnectTimeout):
                        if position == len(addresses):  # e.g. IPv6 that leads nowhere
                            raise
        except AlertRefused as exc:
            return str(exc)
        except httpx.HTTPError as exc:
            error = f"could not be reached ({type(exc).__name__})"
            continue
        if response.is_success:
            return None
        error = f"answered HTTP {response.status_code}"
        if response.status_code < 500 and response.status_code != 429:
            return error
    return error


@dataclass
class _Alert:
    payload: dict[str, Any]
    subject: str
    url: str | None
    email: str | None


async def _prepare(
    db: AsyncSession, vault: Vault, settings: Settings, org_id: uuid.UUID, snapshot_id: uuid.UUID
) -> _Alert | None:
    snapshot = await db.get(SchemaSnapshot, snapshot_id)
    if snapshot is None or not snapshot.changed_from_previous:
        return None
    schedule = await db.get(SnapshotSchedule, snapshot.connection_id)
    connection = await db.get(DatabaseConnection, snapshot.connection_id)
    if schedule is None or connection is None:
        return None
    url = None
    if schedule.webhook_key_id is not None and schedule.webhook_ciphertext is not None:
        sealed = SealedSecret(schedule.webhook_key_id, schedule.webhook_ciphertext)
        url = (await vault.decrypt(db, org_id, webhook_record(connection.id), sealed))["url"]
    email = None
    if schedule.alert_email and mail_configured(settings):
        email = await db.scalar(  # only while they still belong to the organization
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(User.id == schedule.created_by, Membership.org_id == org_id)
        )
    if url is None and email is None:
        return None
    previous = await db.scalar(
        select(SchemaSnapshot)
        .where(
            SchemaSnapshot.connection_id == snapshot.connection_id,
            SchemaSnapshot.version < snapshot.version,
        )
        .order_by(SchemaSnapshot.version.desc())
        .limit(1)
    )
    counts: dict[str, int] = {}
    if previous is not None:
        diff = await diff_snapshots(db, previous, snapshot, max_changes=0)
        counts = {k: getattr(diff.summary, k) for k in ("added", "removed", "modified")}
    what = ", ".join(f"{n} {k}" for k, n in counts.items() if n) or "changed"
    subject = f"Schema drift: {connection.name} ({connection.environment})"
    link = None
    if settings.public_url:
        link = (
            f"{settings.public_url.rstrip('/')}/orgs/{org_id}/schemas"
            f"?project={snapshot.project_id}&connection={snapshot.connection_id}"
        )
    line = f"{subject}: {what} since version {previous.version if previous else '?'}."
    return _Alert(
        # "text" is what Slack, Mattermost and similar incoming webhooks display.
        payload={
            "text": f"{line} {link}" if link else line,
            "event": "schema.drift_detected",
            "connection": {"id": str(connection.id), "name": connection.name,
                           "environment": connection.environment, "engine": snapshot.engine},
            "snapshot": {"id": str(snapshot.id), "version": snapshot.version,
                         "previous_version": previous.version if previous else None},
            "changes": counts, "url": link,
        },
        subject=subject, url=url, email=email,
    )  # fmt: skip


async def send_drift_alert(
    database: Database, vault: Vault, settings: Settings, org_id: uuid.UUID, snapshot_id: uuid.UUID
) -> None:
    """Tell whoever the schedule names. Nothing is sent when the snapshot shows no change."""
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        alert = await _prepare(db, vault, settings, org_id, snapshot_id)
        snapshot = await db.get(SchemaSnapshot, snapshot_id)
        connection_id = snapshot.connection_id if snapshot else None
    if alert is None:
        return
    if alert.email is not None:
        await send_mail(settings, alert.email, alert.subject, alert.payload["text"] + "\n")
    error = None
    if alert.url is not None:
        error = await post(alert.url, alert.payload, settings)
        if error is not None:
            log.warning("drift_webhook_failed", connection_id=str(connection_id), reason=error)
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        schedule = await db.get(SnapshotSchedule, connection_id)
        if schedule is not None:
            schedule.last_alert_at = utcnow()
            schedule.last_alert_error = error[:200] if error else None
