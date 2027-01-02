# Change passport

A passport is one record of the evidence about an analysed change, to keep or to hand to
someone who does not use DBChangeLab. Create it on the **Change Passports** page; creating
needs the developer role or above, reading and exporting need the viewer role.

## Contents

| Section | From |
|---|---|
| Change | Content SHA-256, migration path, parsed statements |
| Database | Engine, server version, connection name and environment, the connector's declared capabilities |
| Application versions | Repository, commit and archive hash of the scans used |
| Schema, workload, dependency graph | Fingerprints, versions and times. The graph itself is referenced, not copied |
| Impact, compatibility, data contracts | Stored results. Sampled rows are left out |
| Benchmarks, failure rehearsals | Runs of exactly this change, with their settings |
| Risk estimate | The latest assessment of the change |
| Approval, deployment, verification | From [post-deployment verification](post-deployment-verification.md) |
| Limitations, tools, reproduce | What the evidence does not show, versions and how to repeat it |

The evidence is the set the latest risk assessment used, so the passport and the verdict agree.
A section without evidence says `not_available` and why. It is never left out or filled in.

## Sealing and verifying

The passport is a copy taken when you create it. Later evidence needs a new passport; the
application cannot update a stored one. The SHA-256 is over the document as JSON with sorted
keys, no spaces and UTF-8 text. To check a JSON export:

```bash
python3 -c 'import hashlib,json,sys; b=json.load(open(sys.argv[1])); d=json.dumps(b["document"],sort_keys=True,separators=(",",":"),ensure_ascii=False); print(hashlib.sha256(d.encode()).hexdigest()==b["sha256"])' passport.json
```

The hash shows that a file matches what was sealed only when you compare it with the hash in
DBChangeLab: anyone who edits a file can recompute it.

With `DBCL_PASSPORT_SIGNING_KEY` set (the production stack generates one), a new passport is also
signed with Ed25519 over the text `dbchangelab-passport-v1:<sha256>`. Exports contain the signature
and `GET /projects/{id}/passport-signing-key` gives the public key. Get that key through a channel
you trust, not with the file. Passports made before the key was set stay unsigned.

## Exports

JSON, Markdown, HTML (one file, no scripts, no external resources) and PDF. The PDF covers Latin,
Greek and Cyrillic text; a character its fonts lack is shown as its code (`\u8868`).

## Secrets and private data

The connection's stored secrets and passwords in URLs or `key=value` text are replaced in every
field. This cannot recognise every secret written into SQL. A passport contains object names,
statements, normalised queries, experiment SQL and people's display names: review it before
sending it outside your organization.

## Limitations

- The dependency graph and schema are identified, not embedded, so reproducing needs access
  to a database and repository that match.
- Deployment information is what was entered at verification.
- At most the 20 latest verifications of the change are included.
