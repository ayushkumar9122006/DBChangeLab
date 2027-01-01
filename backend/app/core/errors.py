"""Application error hierarchy rendered as RFC 9457 problem details."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    status: int = 500
    code: str = "internal_error"
    title: str = "Internal server error"

    def __init__(self, detail: str | None = None, *, extra: dict[str, Any] | None = None):
        super().__init__(detail or self.title)
        self.detail = detail or self.title
        self.extra = extra or {}


class BadRequest(AppError):
    status, code, title = 400, "bad_request", "Bad request"


class AuthenticationRequired(AppError):
    status, code, title = 401, "authentication_required", "Authentication required"


class InvalidCredentials(AppError):
    status, code, title = 401, "invalid_credentials", "Invalid email or password"


class MfaRequired(AppError):
    status, code, title = 401, "mfa_required", "Enter the code from your authenticator app"


class InvalidMfaCode(AppError):
    status, code, title = 401, "invalid_mfa_code", "The code is not valid"


class CsrfFailed(AppError):
    status, code, title = 403, "csrf_failed", "CSRF token missing or invalid"


class PermissionDenied(AppError):
    status, code, title = 403, "permission_denied", "Permission denied"


class MfaSetupRequired(AppError):
    status, code, title = 403, "mfa_setup_required", "Two-factor authentication is required"


class EmailVerificationRequired(AppError):
    status, code, title = 403, "email_verification_required", "Confirm your email address first"


class NotFound(AppError):
    status, code, title = 404, "not_found", "Resource not found"


class Conflict(AppError):
    status, code, title = 409, "conflict", "Conflict"


class QuotaExceeded(AppError):
    status, code, title = 409, "quota_exceeded", "Quota exceeded"


class UnsupportedMediaType(AppError):
    status, code, title = 415, "unsupported_media_type", "Unsupported media type"


class RateLimited(AppError):
    status, code, title = 429, "rate_limited", "Too many requests"

    def __init__(self, retry_after_s: int):
        super().__init__("Too many requests; retry later.", extra={"retry_after": retry_after_s})
        self.retry_after_s = retry_after_s


class ServiceUnavailable(AppError):
    status, code, title = 503, "service_unavailable", "Service unavailable"


class InvalidInput(AppError):
    """Semantically invalid input that passed schema validation (e.g. adapter config)."""

    status, code, title = 422, "invalid_input", "Invalid input"
