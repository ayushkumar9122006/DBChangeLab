"""Executes source scan jobs (in the worker process).

Fetch → extract into a private temporary directory → analyse → store facts → delete
the checkout. No internal-database transaction stays open while GitHub is contacted or
the code is analysed; heartbeats, progress and cancellation work as for snapshot jobs.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dbchangelab_analysis import (
    InventoryLimits,
    ScanCancelled,
    ScanMonitor,
    ScanOptions,
    ScanResult,
    scan_directory,
)
from sqlalchemy import select

from app.audit.service import Outcome, record
from app.core.config import Settings
from app.core.db import Database, set_tenant_context
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobStatus
from app.jobs.service import finish, utcnow
from app.observability.logging import get_logger
from app.source import service, tokens
from app.source.archive import ArchiveError, extract
from app.source.github import GithubClient, GithubError, validate_ref
from app.source.models import GithubInstallation, SourceRepository
from app.source.providers import CLIENTS, parse_repository
from app.vault.service import Vault

log = get_logger(__name__)

# Replaced in tests to talk to a fake GitHub.
github_client_factory: Callable[[Settings], GithubClient] = GithubClient


def client_for(provider: str, settings: Settings) -> GithubClient:
    return CLIENTS.get(provider, github_client_factory)(settings)


@dataclass
class ScanOutcome:
    retry_in: float | None = None


@dataclass
class _Shared:
    progress: float = 0.0
    message: str = "Starting"
    cancel: bool = False


@dataclass
class _Claim:
    repository_id: uuid.UUID
    project_id: uuid.UUID
    provider: str
    full_name: str
    default_branch: str
    access: str
    installation: int | None
    token: str | None = field(repr=False)
    ref: str | None
    created_by: uuid.UUID | None
    attempt: int
    max_attempts: int


@dataclass
class _Fetched:
    ref: str = ""
    sha: str = ""
    archive_sha256: str = ""
    result: ScanResult | None = None
    error: dict[str, Any] | None = None
    cancelled: bool = False
    notes: list[str] = field(default_factory=list)


async def _claim(
    database: Database, settings: Settings, vault: Vault, job_id: uuid.UUID, org_id: uuid.UUID
) -> _Claim | None:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
        )
        if job is None or job.status in FINAL_STATUSES:
            return None
        now = utcnow()
        if job.cancel_requested:
            finish(
                job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."}
            )
            return None
        if (
            job.status == JobStatus.RUNNING.value
            and job.heartbeat_at is not None
            and (now - job.heartbeat_at).total_seconds() < settings.job_stale_after_s
        ):
            return None
        job.status = JobStatus.RUNNING.value
        job.attempts += 1
        job.started_at = job.started_at or now
        job.heartbeat_at = now
        job.progress = 0.0
        job.progress_message = "Resolving commit"
        repo = await db.scalar(
            select(SourceRepository).where(
                SourceRepository.id == job.resource_id, SourceRepository.org_id == org_id
            )
        )
        if repo is None:
            finish(
                job,
                JobStatus.FAILED,
                error={
                    "category": "configuration_error",
                    "message": "The repository no longer exists.",
                },
            )
            return None
        installation: int | None = None
        if repo.access == "github_app":
            inst = (
                await db.get(GithubInstallation, repo.installation_id)
                if repo.installation_id
                else None
            )
            if inst is None or inst.org_id != org_id:
                finish(job, JobStatus.FAILED, error={
                    "category": "configuration_error",
                    "message": "The repository's GitHub App installation is no longer linked.",
                })  # fmt: skip
                return None
            installation = inst.installation_id
        stored: str | None = None
        if repo.access == "token":
            stored = await tokens.read(db, vault, repo)
            if stored is None:
                finish(job, JobStatus.FAILED, error={
                    "category": "configuration_error",
                    "message": "The repository has no access token.",
                })  # fmt: skip
                return None
        return _Claim(
            repository_id=repo.id, project_id=repo.project_id, full_name=repo.full_name,
            provider=repo.provider,
            default_branch=repo.default_branch, access=repo.access, installation=installation, token=stored,
            ref=job.params.get("ref"), created_by=job.created_by, attempt=job.attempts,
            max_attempts=job.max_attempts,
        )  # fmt: skip


async def _beat(database: Database, job_id: uuid.UUID, org_id: uuid.UUID, shared: _Shared) -> None:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.get(BackgroundJob, job_id)
        if job is None:
            shared.cancel = True
            return
        job.heartbeat_at = utcnow()
        job.progress = round(min(shared.progress, 0.99), 4)
        job.progress_message = shared.message[:200]
        if job.cancel_requested:
            shared.cancel = True


async def _with_heartbeat[T](
    database: Database,
    settings: Settings,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
    shared: _Shared,
    work: asyncio.Future[T],
) -> T:
    while True:
        done, _ = await asyncio.wait({work}, timeout=settings.job_heartbeat_interval_s)
        if done:
            return work.result()
        try:
            await _beat(database, job_id, org_id, shared)
        except Exception:  # a heartbeat failure must not abort the scan
            log.warning("job_heartbeat_failed", job_id=str(job_id))


async def _fetch_and_scan(
    database: Database, settings: Settings, claim: _Claim, job_id: uuid.UUID, org_id: uuid.UUID
) -> _Fetched:
    client = client_for(claim.provider, settings)
    shared = _Shared()
    out = _Fetched()
    _, owner, name = parse_repository(claim.full_name)
    started = time.monotonic()
    # mkdtemp creates the directory with mode 0700 (private to the worker's user).
    workdir = Path(
        await asyncio.to_thread(tempfile.mkdtemp, "", "dbcl-scan-", settings.source_work_dir)
    )
    try:
        token = None
        if claim.access == "github_app":
            assert claim.installation is not None
            token = await client.installation_token(claim.installation, name)
        else:
            token = claim.token or client.public_token()
        # With the server's token, a repository made private since it was added is readable.
        public_with_token = claim.access == "public" and token is not None
        if public_with_token and (await client.repository(owner, name, token)).private:
            raise GithubError("not_found", f"{claim.full_name} is not a public repository.")
        out.ref = validate_ref(claim.ref or claim.default_branch)
        shared.message = f"Resolving {out.ref}"
        out.sha = await client.resolve_commit(owner, name, out.ref, token)
        shared.progress, shared.message = 0.05, f"Downloading {out.sha[:12]}"
        archive = workdir / "archive.tar.gz"
        download = asyncio.ensure_future(
            client.download_archive(owner, name, out.sha, archive, token)
        )
        out.archive_sha256 = await _with_heartbeat(
            database, settings, job_id, org_id, shared, download
        )
        token = None  # not needed any more
        if shared.cancel:
            out.cancelled = True
            return out
        shared.progress, shared.message = 0.25, "Extracting"
        checkout = workdir / "src"
        await asyncio.to_thread(checkout.mkdir)
        unpack = asyncio.ensure_future(asyncio.to_thread(
            extract, archive, checkout,
            max_files=settings.source_extract_max_files, max_bytes=settings.source_extract_max_bytes,
        ))  # fmt: skip
        stats = await _with_heartbeat(database, settings, job_id, org_id, shared, unpack)
        await asyncio.to_thread(archive.unlink)
        if stats.skipped_links:
            out.notes.append(
                f"{stats.skipped_links} symbolic or hard link(s) in the repository were not followed"
            )
        if shared.cancel:
            out.cancelled = True
            return out

        def progress(done: int, total: int) -> None:
            shared.progress = 0.3 + 0.65 * (done / total if total else 1)
            shared.message = f"Analysing files ({done}/{total})"

        remaining = settings.source_scan_timeout_s - (time.monotonic() - started)
        options = ScanOptions(
            limits=InventoryLimits(max_files=settings.source_max_files, max_file_bytes=settings.source_max_file_bytes,
                                   max_total_bytes=settings.source_extract_max_bytes),
            time_limit_s=max(remaining, 1.0),
        )  # fmt: skip
        monitor = ScanMonitor(progress=progress, cancelled=lambda: shared.cancel)
        analyse = asyncio.ensure_future(
            asyncio.to_thread(scan_directory, checkout, options, monitor)
        )
        result = await _with_heartbeat(database, settings, job_id, org_id, shared, analyse)
        for note in out.notes:
            result.limitations.append(note[0].upper() + note[1:] + ".")
        out.result = result
    except ScanCancelled:
        out.cancelled = True
    except GithubError as exc:
        out.error = exc.to_dict()
    except ArchiveError as exc:
        out.error = {"category": exc.category, "message": exc.message, "retryable": False}
    except ValueError as exc:
        out.error = {"category": "invalid_input", "message": str(exc), "retryable": False}
    finally:
        # The checkout is deleted in every case: no repository content outlives the job.
        await asyncio.to_thread(shutil.rmtree, workdir, True)
    return out


async def run_source_scan_job(
    database: Database, settings: Settings, vault: Vault, job_id: uuid.UUID, org_id: uuid.UUID
) -> ScanOutcome:
    claim = await _claim(database, settings, vault, job_id, org_id)
    if claim is None:
        return ScanOutcome()
    try:
        fetched = await asyncio.wait_for(
            _fetch_and_scan(database, settings, claim, job_id, org_id),
            settings.source_scan_timeout_s + 60,
        )
    except TimeoutError:
        fetched = _Fetched(error={
            "category": "timeout",
            "message": f"The scan did not finish within {settings.source_scan_timeout_s} s.",
            "retryable": False,
        })  # fmt: skip
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
        )
        if job is None:
            return ScanOutcome()
        if fetched.result is not None and not job.cancel_requested:
            repo = await db.get(SourceRepository, claim.repository_id)
            if repo is None:
                finish(
                    job,
                    JobStatus.FAILED,
                    error={
                        "category": "configuration_error",
                        "message": "The repository was deleted.",
                    },
                )
                return ScanOutcome()
            scan = await service.store_scan(
                db, repo=repo, job_id=job.id, ref=fetched.ref, commit_sha=fetched.sha,
                archive_sha256=fetched.archive_sha256, created_by=claim.created_by, result=fetched.result,
            )  # fmt: skip
            finish(job, JobStatus.SUCCEEDED, result={
                "scan_id": str(scan.id), "commit_sha": scan.commit_sha, "complete": scan.complete,
                "facts": scan.stats.get("facts", 0), "components": scan.stats.get("components", {}),
            })  # fmt: skip
            await record(
                db, "source.scan.complete", org_id=org_id, actor_user_id=claim.created_by,
                resource_type="source_scan", resource_id=scan.id,
                details={"repository_id": str(repo.id), "commit_sha": scan.commit_sha,
                         "facts": scan.stats.get("facts", 0), "job_id": str(job.id)},
            )  # fmt: skip
            return ScanOutcome()
        if fetched.cancelled or job.cancel_requested:
            finish(
                job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."}
            )
            return ScanOutcome()
        error = fetched.error or {
            "category": "internal_error",
            "message": "Unknown failure.",
            "retryable": False,
        }
        if error.get("retryable") and claim.attempt < claim.max_attempts:
            retry_in = float(settings.source_scan_retry_base_s * 2 ** (claim.attempt - 1))
            # Waiting less than GitHub asked for would only spend another attempt.
            retry_in = min(
                max(retry_in, float(error.get("retry_after_s") or 0)),
                float(settings.source_scan_max_retry_delay_s),
            )
            job.status = JobStatus.QUEUED.value
            job.error = {**error, "will_retry_in_s": retry_in}
            job.progress_message = f"Attempt {claim.attempt} failed; retrying"
            return ScanOutcome(retry_in=retry_in)
        finish(job, JobStatus.FAILED, error=error)
        await record(
            db, "source.scan.complete", outcome=Outcome.FAILURE, org_id=org_id,
            actor_user_id=claim.created_by, resource_type="source_repository",
            resource_id=claim.repository_id, details={"job_id": str(job.id), "error": error.get("category")},
        )  # fmt: skip
    return ScanOutcome()
