"""Repositories, GitHub App installations and source scan results.

Scan results hold facts about the code (paths, line numbers, symbols, table names,
content hashes). Source text is not stored, except query text when the repository's
``store_query_text`` setting is enabled.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin, TimestampMixin


class GithubInstallation(IdMixin, TimestampMixin, Base):
    """A GitHub App installation linked to an organization after verifying, through the
    installing user's OAuth authorization, that the user can access it."""

    __tablename__ = "github_installations"
    __table_args__ = (UniqueConstraint("org_id", "installation_id"),)

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    installation_id: Mapped[int] = mapped_column(BigInteger)
    account_login: Mapped[str] = mapped_column(String(100))
    account_type: Mapped[str] = mapped_column(String(32))
    repository_selection: Mapped[str] = mapped_column(String(16))
    permissions: Mapped[dict[str, str]] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class SourceRepository(IdMixin, TimestampMixin, Base):
    __tablename__ = "source_repositories"
    __table_args__ = (UniqueConstraint("project_id", "provider", "full_name"),)

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(16))  # github, gitlab, bitbucket
    full_name: Mapped[str] = mapped_column(String(200))  # owner/name; see providers.py
    external_id: Mapped[int | None] = mapped_column(BigInteger)
    default_branch: Mapped[str] = mapped_column(String(255))
    private: Mapped[bool]
    # "public": fetched anonymously (public repositories only); "github_app": through an
    # installation token scoped to this repository with contents:read.
    access: Mapped[str] = mapped_column(String(16))
    installation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("github_installations.id", ondelete="SET NULL")
    )
    store_query_text: Mapped[bool] = mapped_column(default=False)
    # The secret of the push webhook, encrypted; no webhook when unset.
    webhook_key_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("org_data_keys.id"))
    webhook_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    webhook_received_at: Mapped[datetime | None]
    # access "token": a GitLab or Bitbucket access token, encrypted.
    token_key_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("org_data_keys.id"))
    token_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class SourceScan(IdMixin, Base):
    __tablename__ = "source_scans"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("source_repositories.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("background_jobs.id", ondelete="SET NULL")
    )
    ref: Mapped[str] = mapped_column(String(255))
    commit_sha: Mapped[str] = mapped_column(String(64))
    analyzer_version: Mapped[str] = mapped_column(String(32))
    detectors: Mapped[dict[str, str]] = mapped_column(JSONB)
    complete: Mapped[bool]
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB)
    languages: Mapped[dict[str, int]] = mapped_column(JSONB)
    dependencies: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    migrations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    diagnostics: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    limitations: Mapped[list[str]] = mapped_column(JSONB)
    archive_sha256: Mapped[str] = mapped_column(String(64))
    query_text_stored: Mapped[bool]
    duration_ms: Mapped[float]
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SourceFile(Base):
    __tablename__ = "source_files"

    scan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("source_scans.id", ondelete="CASCADE"), primary_key=True
    )
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    language: Mapped[str] = mapped_column(String(32))
    size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    error_nodes: Mapped[int]


class SourceComponent(IdMixin, Base):
    __tablename__ = "source_components"
    __table_args__ = (
        Index("ix_source_components_scan_kind", "scan_id", "kind"),
        UniqueConstraint("scan_id", "analyzer_id"),
    )

    scan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("source_scans.id", ondelete="CASCADE"))
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    analyzer_id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(String(32))
    framework: Mapped[str] = mapped_column(String(64))
    certainty: Mapped[str] = mapped_column(String(16))
    path: Mapped[str] = mapped_column(Text)
    line: Mapped[int]
    end_line: Mapped[int]
    symbol: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB)


class SourceFact(IdMixin, Base):
    __tablename__ = "source_facts"
    __table_args__ = (
        Index("ix_source_facts_scan_target", "scan_id", "target_name"),
        Index("ix_source_facts_component", "component_id"),
    )

    scan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("source_scans.id", ondelete="CASCADE"))
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    component_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("source_components.id", ondelete="CASCADE")
    )
    analyzer_id: Mapped[str] = mapped_column(String(32))
    detector: Mapped[str] = mapped_column(String(32))
    target_kind: Mapped[str] = mapped_column(String(32))
    target_name: Mapped[str] = mapped_column(Text)
    target_family: Mapped[str] = mapped_column(String(32))
    target_engine: Mapped[str | None] = mapped_column(String(64))
    fields: Mapped[list[str]] = mapped_column(JSONB)
    operation: Mapped[str] = mapped_column(String(16))
    certainty: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    line: Mapped[int]
    end_line: Mapped[int]
    column: Mapped[int]
    symbol: Mapped[str | None] = mapped_column(Text)
    query: Mapped[str | None] = mapped_column(Text)
    query_sha256: Mapped[str | None] = mapped_column(String(64))
    dialect: Mapped[str | None] = mapped_column(String(32))


class SourceCall(IdMixin, Base):
    """A static call or job enqueue between two pieces of code in the scanned repository."""

    __tablename__ = "source_calls"
    __table_args__ = (Index("ix_source_calls_scan", "scan_id"),)

    scan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("source_scans.id", ondelete="CASCADE"))
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    analyzer_id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))  # calls | enqueues
    caller_path: Mapped[str] = mapped_column(Text)
    caller_symbol: Mapped[str | None] = mapped_column(Text)
    caller_component_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("source_components.id", ondelete="CASCADE")
    )
    callee_path: Mapped[str] = mapped_column(Text)
    callee_symbol: Mapped[str | None] = mapped_column(Text)
    callee_component_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("source_components.id", ondelete="CASCADE")
    )
    certainty: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(Text)
    line: Mapped[int]
    end_line: Mapped[int]
    column: Mapped[int]
