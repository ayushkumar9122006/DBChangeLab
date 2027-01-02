from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class GithubStatusOut(BaseModel):
    public_repositories: bool = Field(
        True, description="Public GitHub repositories can always be scanned anonymously."
    )
    app_configured: bool = Field(description="A GitHub App is configured for private repositories.")
    app_slug: str | None = None


class InstallStartOut(BaseModel):
    url: str = Field(description="GitHub page that installs the app; returns to the setup URL.")


class InstallationLinkIn(BaseModel):
    installation_id: int = Field(gt=0)
    code: str = Field(min_length=1, max_length=200, description="OAuth code from the callback")
    state: str = Field(min_length=1, max_length=500)


class InstallationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    installation_id: int
    account_login: str
    account_type: str
    repository_selection: str
    permissions: dict[str, str]
    created_at: datetime


class InstallationRepoOut(BaseModel):
    full_name: str
    private: bool
    default_branch: str


def _checked_token(value: SecretStr) -> SecretStr:
    text = value.get_secret_value()
    # Printable ASCII only: the token goes into a request header.
    if not 8 <= len(text) <= 512 or any(not "!" <= c <= "~" for c in text):
        raise ValueError("a token is 8 to 512 characters without spaces")
    return value


class RepositoryCreate(BaseModel):
    repository: str = Field(
        min_length=3,
        max_length=300,
        description="'owner/name' on GitHub, or a github.com, gitlab.com or bitbucket.org URL",
    )
    access: Literal["public", "github_app", "token"] = "public"
    token: SecretStr | None = Field(
        None,
        description="For access 'token' (GitLab, Bitbucket): an access token that can read this "
        "repository, or 'email:api_token' for Bitbucket. Stored encrypted; never returned.",
    )
    installation_id: uuid.UUID | None = Field(
        None, description="Linked installation (required for access 'github_app')"
    )
    store_query_text: bool = Field(
        False,
        description="Store the text of SQL queries found in the code (clipped, credentials "
        "redacted). Off by default: only hashes, paths and line numbers are stored.",
    )

    @field_validator("token")
    @classmethod
    def _token(cls, value: SecretStr | None) -> SecretStr | None:
        return None if value is None else _checked_token(value)


class TokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: SecretStr

    @field_validator("token")
    @classmethod
    def _token(cls, value: SecretStr) -> SecretStr:
        return _checked_token(value)


class RepositoryUpdate(BaseModel):
    store_query_text: bool | None = None
    default_branch: str | None = Field(None, min_length=1, max_length=255)


class RepositoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    project_id: uuid.UUID
    provider: str
    full_name: str
    default_branch: str
    private: bool
    access: str
    installation_id: uuid.UUID | None
    store_query_text: bool
    html_url: str
    push_webhook: bool = Field(description="A push to the default branch starts a scan.")
    webhook_received_at: datetime | None
    created_at: datetime
    updated_at: datetime


class WebhookSecretOut(BaseModel):
    url: str = Field(description="Where the host should send push events (JSON).")
    secret: str = Field(description="Shown once. Creating it again replaces it.")


class WebhookResultOut(BaseModel):
    scan: Literal["started", "already_running", "not_needed"]


class ScanRequest(BaseModel):
    ref: str | None = Field(
        None, max_length=255, description="Branch, tag or commit; default branch if omitted"
    )


class ScanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    repository_id: uuid.UUID
    project_id: uuid.UUID
    job_id: uuid.UUID | None
    ref: str
    commit_sha: str
    analyzer_version: str
    detectors: dict[str, str]
    complete: bool
    stats: dict[str, Any]
    languages: dict[str, int]
    query_text_stored: bool
    archive_sha256: str
    duration_ms: float
    created_at: datetime


class ScanDetailOut(ScanOut):
    dependencies: list[dict[str, Any]]
    migrations: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]
    limitations: list[str]


class LocationOut(BaseModel):
    path: str
    line: int
    end_line: int
    symbol: str | None
    url: str = Field(description="Link to the lines on the code host at the scanned commit")


class ComponentOut(BaseModel):
    id: uuid.UUID
    kind: str
    name: str
    language: str
    framework: str
    certainty: str
    location: LocationOut
    attributes: dict[str, Any]
    fact_count: int = 0


class TargetOut(BaseModel):
    kind: str
    name: str
    family: str
    engine: str | None
    fields: list[str]


class FactOut(BaseModel):
    id: uuid.UUID
    component_id: uuid.UUID | None
    detector: str
    target: TargetOut
    operation: str
    certainty: str
    reason: str
    location: LocationOut
    query: str | None
    query_sha256: str | None
    dialect: str | None


class FileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    path: str
    language: str
    size: int
    sha256: str | None
    status: str
    error_nodes: int


class TargetSummaryOut(BaseModel):
    """One database object the code refers to, with counts per operation."""

    kind: str
    name: str
    family: str
    engine: str | None
    operations: dict[str, int]
    certainty: dict[str, int]
    components: int
