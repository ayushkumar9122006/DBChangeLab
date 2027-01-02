"""Typed platform configuration.

All configuration comes from environment variables prefixed with ``DBCL_``. Any
setting can alternatively be read from a file by setting ``DBCL_<NAME>_FILE``
(Docker/Kubernetes secrets convention).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "test", "staging", "production"]

# Well-known development key-encryption key shipped in docker-compose.yml so the local
# stack works out of the box. Refused in production. base64("dbchangelab-insecure-dev-kek-32b")
INSECURE_DEV_KEK = "ZGJjaGFuZ2VsYWItaW5zZWN1cmUtZGV2LWtlay0zMmI="  # gitleaks:allow
# Database passwords shipped in this repository; refused in production.
DEFAULT_DB_PASSWORDS = {"dbchangelab", "change-me-for-anything-but-local-dev"}
DEFAULT_BLOCKED_NETWORKS = ["169.254.0.0/16", "fe80::/10", "fd00:ec2::254/128", "0.0.0.0/8"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DBCL_", env_file=None, extra="ignore")

    environment: Environment = "development"
    service_name: str = "dbchangelab-api"
    log_level: str = "INFO"
    log_json: bool = True

    # Internal metadata database (DBChangeLab's own PostgreSQL; never a customer database).
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://dbchangelab:dbchangelab@localhost:5432/dbchangelab"
    )
    database_app_role: str = Field(
        "dbchangelab_app",
        description="Role assumed (SET ROLE) by application connections so that "
        "row-level security applies. Empty string disables (not allowed in production).",
    )
    database_pool_size: int = 10
    database_max_overflow: int = 10
    database_statement_timeout_ms: int = 15_000

    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")
    celery_broker_url: SecretStr | None = None

    # Sessions / cookies
    session_cookie_name: str = "dbcl_session"
    csrf_cookie_name: str = "dbcl_csrf"
    csrf_header_name: str = "X-CSRF-Token"
    session_ttl_hours: int = Field(168, ge=1, le=24 * 90)
    session_idle_timeout_hours: int = Field(24, ge=1)
    cookie_secure: bool = True
    cookie_domain: str | None = None

    # CORS: only needed when the SPA is served from a different origin.
    cors_allowed_origins: list[str] = []

    # Rate limiting
    rate_limit_backend: Literal["redis", "memory"] = "redis"
    login_rate_limit_per_minute: int = 10
    register_rate_limit_per_hour: int = 20

    # Observability
    otel_exporter_otlp_endpoint: str | None = None
    metrics_token: SecretStr | None = Field(
        None, description="Bearer token for GET /metrics. Unset disables the endpoint."
    )

    # Drift alerts
    alert_webhook_allow_private: bool = Field(
        False,
        description="Let alert webhooks use http:// and private addresses (a chat server on your "
        "own network). Anyone who may take snapshots can then make the server call them.",
    )
    alert_retry_base_s: float = Field(2.0, ge=0, le=60)
    passport_signing_key: SecretStr | None = Field(
        None,
        description="Ed25519 private key (32 bytes, base64) that signs new change passports.",
    )

    registration_enabled: bool = Field(
        True, description="Allow self-service sign-up. See python -m app.admin create-user."
    )

    # Single sign-on (OpenID Connect). Issuer, client id, secret and public_url are all needed.
    oidc_issuer: str | None = Field(None, description="Exactly as the provider publishes it.")
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_label: str = Field("single sign-on", max_length=60, description="Name on the button.")
    oidc_allowed_domains: list[str] = Field(
        default_factory=list,
        description="Email domains whose people may sign in, and get an account even while "
        "sign-up is closed. Empty: any, with new accounts only while sign-up is open.",
    )

    # Email (password reset, invitations). All of host, sender and public URL are needed.
    smtp_host: str | None = None
    smtp_port: int = Field(587, ge=1, le=65535)
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    mail_from: str | None = None
    public_url: str | None = Field(None, description="Address users open, for links in email.")
    invitation_ttl_days: int = Field(7, ge=1, le=30)
    invitation_registration_enabled: bool = Field(
        True, description="Invited people may create an account while sign-up is closed."
    )
    password_reset_ttl_minutes: int = Field(30, ge=5, le=1440)
    email_verification_ttl_hours: int = Field(48, ge=1, le=168)
    email_verification_required: bool = Field(
        False, description="Accounts can do nothing but confirm their address until they have."
    )

    # Resource quotas
    quota_organizations_per_user: int = Field(10, ge=1)
    quota_projects_per_org: int = Field(100, ge=1)
    quota_connections_per_org: int = Field(100, ge=1)
    quota_repositories_per_org: int = Field(100, ge=1)
    quota_active_jobs_per_org: int = Field(20, ge=1, description="Queued or running at once.")

    # Secret storage (envelope encryption of external database credentials).
    # KEK: base64-encoded 32 random bytes. Without it, connection secrets cannot be stored.
    secrets_kek: SecretStr | None = None
    secrets_kek_id: str = Field("local-1", pattern=r"^[A-Za-z0-9._-]{1,64}$")
    # Retired KEKs still needed to unwrap existing data keys: "id:base64,id:base64".
    secrets_previous_keks: SecretStr | None = None

    # External database connections
    connection_blocked_networks: list[str] = Field(
        default_factory=lambda: list(DEFAULT_BLOCKED_NETWORKS),
        description="CIDR ranges DBChangeLab must never connect to (SSRF protection).",
    )
    sqlite_allowed_dirs: list[str] = Field(
        default_factory=list,
        description="Directories SQLite and DuckDB connections may read from. Empty disables both.",
    )
    connection_test_timeout_s: int = Field(60, ge=5, le=300)
    connection_operation_timeout_s: int = Field(30, ge=1, le=300)
    connection_test_concurrency: int = Field(8, ge=1, le=64)
    connection_test_rate_per_minute: int = Field(30, ge=1)

    # Schema snapshots (background jobs)
    snapshot_timeout_s: int = Field(
        900, ge=30, le=7200, description="Upper bound for one discovery attempt."
    )
    snapshot_max_attempts: int = Field(3, ge=1, le=10)
    snapshot_retry_base_s: int = Field(
        15, ge=1, le=3600, description="First retry delay; doubles per attempt."
    )
    snapshot_rate_per_hour: int = Field(60, ge=1)
    # Optional AI provider (ADR 0010, 0034). Without a key the assistant uses rules only.
    anthropic_api_key: SecretStr | None = None
    ai_model: str = "claude-opus-5-6"
    assistant_rate_per_hour: int = Field(20, ge=1)
    job_heartbeat_interval_s: float = Field(2.0, gt=0, le=60)
    job_stale_after_s: int = Field(
        120, ge=10, description="A running job without heartbeat for this long may be resumed."
    )

    # Source analysis (repository scans, background jobs)
    github_api_url: str = Field(
        "https://api.github.com",
        description="GitHub REST API base URL (GitHub Enterprise: <host>/api/v3).",
    )
    github_public_token: SecretStr | None = Field(
        None,
        description="Optional token for reading public repositories, which raises GitHub's "
        "anonymous limit of 60 requests an hour. Give it no access to private repositories.",
    )
    github_web_url: str = Field("https://github.com", description="GitHub web URL (OAuth, links).")
    github_app_id: str | None = Field(
        None, description="GitHub App id; enables private repositories."
    )
    github_app_slug: str | None = Field(
        None, description="GitHub App URL name (installation link)."
    )
    github_app_private_key: SecretStr | None = Field(
        None, description="GitHub App private key (PEM). Use DBCL_GITHUB_APP_PRIVATE_KEY_FILE."
    )
    github_app_client_id: str | None = Field(
        None, description="GitHub App OAuth client id (verifies who installed the app)."
    )
    github_app_client_secret: SecretStr | None = None
    github_request_timeout_s: float = Field(30.0, gt=0, le=300)
    source_scan_timeout_s: int = Field(
        900, ge=30, le=7200, description="Upper bound for one fetch-and-analyse attempt."
    )
    source_scan_max_attempts: int = Field(3, ge=1, le=10)
    source_scan_retry_base_s: int = Field(30, ge=1, le=3600)
    source_scan_max_retry_delay_s: int = Field(
        3900, ge=1, description="Longest wait before retrying a scan (GitHub rate limits)."
    )
    source_scan_rate_per_hour: int = Field(30, ge=1)
    source_archive_max_bytes: int = Field(
        200_000_000, ge=1_000_000, description="Largest compressed repository archive accepted."
    )
    source_extract_max_bytes: int = Field(
        1_000_000_000, ge=1_000_000, description="Largest total size of extracted files."
    )
    source_extract_max_files: int = Field(200_000, ge=100)

    # Dependency graphs
    graph_auto_build: bool = Field(
        True, description="Rebuild a project's dependency graph after each scan or snapshot."
    )
    graph_keep_versions: int | None = Field(
        None,
        ge=1,
        description="Keep this many dependency graphs per project, and any older one that a "
        "change analysis was made from. Unset: keep all.",
    )
    graph_build_timeout_s: int = Field(600, ge=10, le=7200)
    graph_build_max_attempts: int = Field(2, ge=1, le=10)
    graph_build_rate_per_hour: int = Field(60, ge=1, description="Manual builds per project.")

    # Change impact analysis
    contract_run_timeout_s: int = Field(600, ge=5, description="Time limit of one run.")
    contract_run_rate_per_hour: int = Field(60, ge=1, description="Runs per organization.")
    experiment_timeout_s: int = Field(600, ge=10, description="Time limit of one experiment.")
    experiment_rate_per_hour: int = Field(20, ge=1, description="Experiments per organization.")
    experiment_max_concurrent: int = Field(2, ge=1, description="Running at once per org.")
    experiment_max_source_mb: int = Field(2048, ge=1, description="Largest database to copy.")
    workload_rate_per_hour: int = Field(60, ge=1, description="Captures and plans per org.")
    change_analysis_rate_per_hour: int = Field(120, ge=1, description="Analyses per project.")
    source_max_files: int = Field(20_000, ge=100, description="Source files analysed per scan.")
    source_max_file_bytes: int = Field(1_000_000, ge=10_000)
    source_work_dir: str | None = Field(
        None, description="Scratch directory for checkouts (deleted after each scan)."
    )

    @property
    def github_app_configured(self) -> bool:
        return bool(
            self.github_app_id
            and self.github_app_slug
            and self.github_app_private_key
            and self.github_app_client_id
            and self.github_app_client_secret
        )

    @model_validator(mode="before")
    @classmethod
    def _read_file_secrets(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        for key, value in os.environ.items():
            if key.startswith("DBCL_") and key.endswith("_FILE"):
                field = key[len("DBCL_") : -len("_FILE")].lower()
                if field in cls.model_fields and field not in data:
                    data[field] = Path(value).read_text(encoding="utf-8").strip()
        return data

    @model_validator(mode="after")
    def _production_guards(self) -> Settings:
        if self.email_verification_required and not (
            self.smtp_host and self.mail_from and self.public_url
        ):
            raise ValueError(
                "DBCL_EMAIL_VERIFICATION_REQUIRED needs DBCL_SMTP_HOST, DBCL_MAIL_FROM and "
                "DBCL_PUBLIC_URL: without them nobody could confirm an address"
            )
        if self.environment == "production":
            if not self.database_app_role:
                raise ValueError("DBCL_DATABASE_APP_ROLE must be set in production")
            if not self.cookie_secure:
                raise ValueError("DBCL_COOKIE_SECURE must be true in production")
            if self.rate_limit_backend != "redis":
                raise ValueError("DBCL_RATE_LIMIT_BACKEND must be 'redis' in production")
            if self.secrets_kek and self.secrets_kek.get_secret_value() == INSECURE_DEV_KEK:
                raise ValueError("the development DBCL_SECRETS_KEK must not be used in production")
            if not self.secrets_kek:
                raise ValueError("DBCL_SECRETS_KEK must be set in production")
            url = urlsplit(self.database_url.get_secret_value())
            if unquote(url.password or "") in DEFAULT_DB_PASSWORDS:
                raise ValueError("the default database password must not be used in production")
        return self

    @property
    def broker_url(self) -> str:
        return (self.celery_broker_url or self.redis_url).get_secret_value()


@lru_cache
def get_settings() -> Settings:
    return Settings()
