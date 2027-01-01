# After release 0.1.0, round 5: framework migrations and email confirmation

The original plan is **still not finished**: see "Not implemented".

## Implemented

- **Change analysis of Rails, Laravel, Doctrine and Entity Framework Core migrations.** They were only
  listed with their tables before. Now they are read into ordered operations, so impact, risk and
  compatibility checks work on them as on SQL, Alembic and Django migrations. Code that cannot be read
  (loops over records, computed names) is reported as not analysed.
- **Framework defaults are included:** index, key and constraint names, types per engine, the
  behaviour of the stated Rails version, and what Laravel's `change()` keeps or drops.
- **Email confirmation.** New accounts get a link when a mail server is set up. Account settings show
  the state and send a new link. `DBCL_EMAIL_VERIFICATION_REQUIRED` blocks unconfirmed accounts.
  Operators can confirm with `python -m app.admin verify-email`.

## Important files

- `analysis/src/dbchangelab_analysis/migrations/{rails,php,efcore,code}.py`, `naming.py`;
  tests `analysis/tests/test_framework_migrations.py` and `analysis/tests/frameworks/`.
- `backend/app/auth/{account,account_router,deps,router}.py`,
  `backend/alembic/versions/0020_email_verification.py`.
- `frontend/src/features/auth/VerifyEmailPages.tsx`, `features/settings/AccountPage.tsx`.

## Decisions

- **The frameworks are the reference.** The tests compare our reading with SQL recorded from the real
  framework, not with what we expect it to do. This found several mistakes while building.
- **A link confirms only the signed-in account it was sent for.** Otherwise someone could register with
  another person's address and have them confirm it by clicking.
- **Confirming needs a click,** because mail scanners open links.
- **Invitations and password resets do not confirm an address:** their links can also be handed over
  by an administrator.
- **Existing accounts start unconfirmed,** and requiring confirmation is off by default.

## Tests

| Suite | Result |
|---|---|
| Analysis | 101 passed (17 new) |
| Backend | 258 passed, 47 skipped (they need MySQL or MariaDB; CI runs them) |
| Frontend | 71 passed (4 new) |
| Database migration up, down, up, check | passed |
| Smoke test on the Compose stack | passed; the GitHub scan step was refused here by GitHub's anonymous limit, CI runs it |
| Production drill | passed |

## Real integrations verified

- Active Record 7.2.2 and illuminate/database 13.49.0 ran the test migrations on PostgreSQL 16 and
  MySQL 8.4. `dotnet ef` 9.0.4 generated the Entity Framework migrations and their PostgreSQL script;
  that script was not run on a database.
- The Rails reader read all 321 migrations of four published gems (decidim-core, solidus_core,
  spree_core, alchemy_cms): 1,565 operations, 81 of them marked not analysed. The results were
  counted, not checked one by one. Laravel and Entity Framework were not tried on public projects.
- Email confirmation was walked through in a browser against the running stack with a local mail
  server: register, blocked, open the link on another device, sign in, confirm, continue.

## Not implemented

- Needs the owner: licences for SQL Server, DynamoDB Local and Oracle; paid cloud databases; a GitHub
  App, Claude API key, mail provider and single sign-on provider; an independent security review;
  creating the `v0.1.0` tag.
- Still buildable: more databases, JavaScript migration builders (Knex, Sequelize, TypeORM), and the
  other items under "Not implemented" in [status](../status.md).

## Limitations

- Rails renames the indexes of a renamed column; that is not shown.
- Doctrine was not run. Other framework versions follow their documentation.
- No message was sent through a real mail provider.

## Security

- Tokens are stored as hashes, work once, expire, and replace each other. Requests are rate-limited
  and audited. Requiring confirmation is enforced by the server, not only by the pages.
- Migration code is never run, and operations hold no SQL text, defaults or literal values.

## Next

Approval, then another round from "Still buildable", or the items that need the owner.
