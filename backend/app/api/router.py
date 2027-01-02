from fastapi import APIRouter

from app.assistant.router import router as assistant_router
from app.audit.router import router as audit_router
from app.auth.account_router import router as account_router
from app.auth.oidc_router import router as oidc_router
from app.auth.router import router as auth_router
from app.changes.router import router as changes_router
from app.compatibility.router import router as compatibility_router
from app.connections.router import router as connections_router
from app.contracts.router import router as contracts_router
from app.experiments.router import router as experiments_router
from app.graph.router import router as graph_router
from app.jobs.router import router as jobs_router
from app.organizations.router import router as organizations_router
from app.passports.router import router as passports_router
from app.projects.router import router as projects_router
from app.risk.router import router as risk_router
from app.snapshots.router import router as snapshots_router
from app.source.router import router as source_router
from app.verification.router import router as verification_router
from app.workload.router import router as workload_router

api_v1 = APIRouter(prefix="/api/v1")
api_v1.include_router(auth_router)
api_v1.include_router(account_router)
api_v1.include_router(oidc_router)
api_v1.include_router(organizations_router)
api_v1.include_router(projects_router)
api_v1.include_router(connections_router)
api_v1.include_router(snapshots_router)
api_v1.include_router(source_router)
api_v1.include_router(graph_router)
api_v1.include_router(changes_router)
api_v1.include_router(compatibility_router)
api_v1.include_router(contracts_router)
api_v1.include_router(workload_router)
api_v1.include_router(experiments_router)
api_v1.include_router(risk_router)
api_v1.include_router(verification_router)
api_v1.include_router(passports_router)
api_v1.include_router(assistant_router)
api_v1.include_router(jobs_router)
api_v1.include_router(audit_router)

# Endpoints that intentionally require no authentication. Every other /api/v1 route
# must depend on authentication or a permission (enforced by tests).
PUBLIC_ENDPOINTS = frozenset(
    {
        ("POST", "/api/v1/auth/register"),
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/password-reset"),
        ("POST", "/api/v1/auth/invitations/preview"),
        ("POST", "/api/v1/auth/password-reset/confirm"),
        # Single sign-on: the provider's answer, or a cookie signed by this server, decides.
        ("GET", "/api/v1/auth/options"),
        ("GET", "/api/v1/auth/oidc/start"),
        ("GET", "/api/v1/auth/oidc/callback"),
        ("POST", "/api/v1/auth/oidc/code"),
        # Authenticated by the webhook secret of the one repository it names.
        ("POST", "/api/v1/webhooks/push/{org}/{repository_id}"),
    }
)
