# Release checklist (0.1.0)

## Verified

- [x] All automated suites pass ([test report](test-report.md))
- [x] Every connector passes conformance on every version it claims
- [x] Every operation enforces authentication, role and tenant
- [x] No known vulnerable dependency; images scanned; no secret in git
- [x] Production stack deploys, scales workers, backs up, restores and rotates its key
- [x] Migrations upgrade from empty, downgrade and upgrade again
- [x] API document and generated client match the code
- [x] Support matrix generated from test evidence
- [x] Limitations, security and performance documented

## For the owner, before publishing

- [x] Review and approve this phase
- [x] Merge the release branch into the default branch
- [x] Create the `v0.1.0` tag
- [ ] Publish release notes on GitHub, if wanted

## For each deployment

- [ ] Follow [deployment.md](../deployment.md) with a real certificate and DNS name
- [ ] Store the encryption key apart from database backups
- [ ] Schedule backups, copy them off the host, and rehearse a restore with real data
- [ ] Connect an alert receiver
- [ ] Decide which networks database connections may reach ([configuration](../configuration.md))
- [ ] Use a read-only account for every connected database
- [ ] Independent security review before storing production credentials

## Never exercised, so check before relying on it

- [ ] A real GitHub App for private repositories
- [ ] The Claude provider for the assistant (costs money)
- [ ] Trace export to a collector
- [ ] Any cloud platform or managed database
