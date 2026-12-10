# ADR 0021: GitHub access: anonymous for public repositories, GitHub App for private ones

- **Status:** Accepted (Phase 4, 2026-12-10)

## Decision

- **Public repositories** are read anonymously through the GitHub REST API and archive
  download (`/repos/{owner}/{name}/tarball/{sha}`). No setup is needed. GitHub's
  unauthenticated limits apply (60 requests an hour per IP); adding a repository uses one
  request and each scan two (commit lookup and archive).
- **Private repositories** need a GitHub App registered by the operator (not an OAuth app
  and not personal access tokens):
  - App permissions: `contents: read`, `metadata: read`. Nothing else.
  - Each scan creates an installation token **narrowed to the one repository and those two
    permissions**. The token lives in memory for the duration of the download and is never
    stored or logged. The archive host's redirect is followed **without** the token.
  - Linking an installation to an organization: `POST /github/install` returns GitHub's
    install URL with a signed `state` (HMAC, bound to organization, user and a 15-minute
    expiry). GitHub returns to the App's Setup URL (`/github/setup` in the web app) with
    `installation_id`, `code` and `state`. The server checks the state, exchanges the code for
    a user token, checks that the installation is in that user's `/user/installations`, and
    discards the user token. A user cannot link an installation they cannot see on GitHub.
  - The App's private key and client secret are server settings (`DBCL_GITHUB_APP_*`), never
    stored in the database.
- Repository content is fetched as an archive into a temporary directory and deleted after
  the scan. Only findings are stored (see ADR 0022).
- Rate-limited requests are retried after GitHub's reset time (capped), not after the short
  backoff, so a scan does not waste attempts.

## Alternatives considered

- OAuth app with `repo` scope: grants read and **write** access to every repository the user
  can reach. That is not least privilege.
- Personal access tokens stored per organization: long-lived secrets with broad scope.
- `git clone`: needs git in the image, fetches history (larger, and may include secrets
  removed in later commits), and makes credential handling harder.
