# After release 0.1.0, round 8: five more databases

The original plan is **still not finished**: see "Not implemented".

## Implemented

Connectors for **VictoriaMetrics, Apache Pinot, JanusGraph, H2 and Aerospike**. Each connects,
checks permissions, discovers metadata, takes snapshots and shows differences. There are now 34.

## Important files

Under `connectors/src/dbchangelab_connectors/`: `time_series/victoriametrics.py`,
`analytical/pinot.py`, `graph/janusgraph.py`, `relational/h2.py`, `key_value/aerospike.py` and their
discovery files. Test servers in `connectors/tests/containers/compose.yml`; CI groups in
`.github/workflows/ci.yml`.

## Decisions

- **JanusGraph:** Gremlin Server runs any Groovy it receives, so only the adapter's fixed scripts
  are sent and no free queries are offered.
- **Aerospike** is spoken to with its own status protocol and a fixed list of reading commands; no
  new runtime dependency. The `aerospike` client is a development dependency that seeds the tests.
- **H2** is reached through its PostgreSQL server mode with the existing driver.
- **Where an engine does not tell an account its rights** (Pinot, H2), the check says "unknown"
  rather than trying a write.

## Tests

| Suite | Result |
|---|---|
| Conformance of the five connectors | 102 passed, 108 skipped (they belong to other engines) |
| Connectors, unit | 283 passed |
| Full project checks | passed: backend 259 passed and 47 skipped, analysis 119, frontend 71, migration up and down; production drill passed |
| Smoke test on the Compose stack | passed, without its GitHub scan step |
| The five connectors through the running product | all five connected and took a snapshot |
| CI on `fc0546c` | all 16 jobs passed, after one failed run: a formatting error, and a Pinot test timeout too short for a cold server |

## Real integrations verified

VictoriaMetrics 1.110, Apache Pinot 1.3, JanusGraph 1.1, H2 2.3.232 and Aerospike Community 8.0,
each as one node. TLS was tested for VictoriaMetrics, Pinot and JanusGraph; H2's server mode and
Aerospike Community have none.

## Not implemented

- **OpenTSDB.** It has no official container image. The third-party one (`petergrace/opentsdb-docker`,
  built in 2020) starts and reports 2.4.0; no connector has been built on it.
- Needs the owner: licences for SQL Server, Oracle and DynamoDB Local (also Db2, SAP HANA,
  Couchbase), paid cloud databases, a GitHub App, Claude API key, mail and single sign-on providers,
  an independent security review, creating the `v0.1.0` tag.
- The other items under "Not implemented" in [status](../status.md).

## Limitations

See [known limitations](../release/known-limitations.md).

## Security

- VictoriaMetrics, JanusGraph and Aerospike (as tested) have no account limited to reading: only
  the adapter keeps them read-only, and the permission check says the account can write.
- A JanusGraph account can run code on the database server. DBChangeLab sends only its own scripts,
  but the stored credential has that power.
- H2, and Aerospike Community, do not encrypt traffic.

## Next

Approval, then the missing features (scheduled drift alerts, SSH tunnels, single sign-on and so on).
