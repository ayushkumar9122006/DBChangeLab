# Data contracts

A data contract is a rule the data must satisfy beyond what the schema enforces. Contracts are
defined per project, versioned, and run read-only against an SQL or MongoDB connection (see the
[support matrix](database-support-matrix.md)). Redis is not supported.

## Rule types

| Type | Meaning | Example |
|---|---|---|
| `not_null` | Columns are never null | a business identifier |
| `unique` | No two rows share the values (nulls ignored) | user email |
| `range` | A column stays within bounds | order amount is not negative |
| `allowed_values` | A column holds only listed values | status |
| `required_when` | Columns are present when a condition holds | a completed order has a completion time |
| `reference` | Values exist in another table | payment reference |
| `compare` | An invariant between two columns | `updated_at >= created_at` |
| `metric` | count, count distinct, sum, min or max; never passes or fails | totals before and after |

Most rules accept `where`, a list of `{column, op, value}` conditions joined with AND. There is
no free-form SQL: statements are generated from the rule, names are quoted and values are
escaped literals. Each contract has a severity: critical, high, medium or low.

Time bounds are fixed values; "not older than 30 days" relative to now cannot be expressed.

## MongoDB

The table is a collection of the connection's database and a column is a field (`note.by` reaches
into a sub-document). The rules run as read-only aggregations.

- A missing field counts as null.
- Values are compared within one BSON type: a string is outside a number range.
- A field that no document has is an error, so a mistyped name cannot pass.
- `compare` between values of different types follows BSON's type order.
- Bounds are numbers or strings; date fields cannot be given a range yet.
- Rows are identified by `_id`.

## Versions and history

Editing a contract adds an immutable version. Archiving stops it from running; its versions and
earlier results are kept. Each run stores the definitions it executed.

## Runs and verdicts

A run is a background job over all active contracts (the API can also take a chosen list).

| Verdict | When |
|---|---|
| `block` | A critical or high contract is violated |
| `inconclusive` | No block, but a contract could not be evaluated |
| `warning` | Only medium or low contracts are violated |
| `pass` | Every contract was evaluated and none is violated |

A contract over zero rows passes; the page and report say that nothing was tested.

## Before and after

Compare any two runs of a project, for example before and after a migration, or the source and
the target of a data move. Per contract: newly violated, fixed, worse, better, still violated,
value changed, unchanged, or not comparable (different version, an error, or only in one run).

To validate a migration transformation, apply it yourself to a test database (DBChangeLab does
not execute it), run the same contracts before and after, and compare. `metric` contracts show
whether counts and sums were preserved.

## Violation evidence

Each result has the violation count, the statement that ran and up to 5 sample rows, identified
by the primary key from the latest schema snapshot (or a column named `id`). Numbers, booleans,
dates and UUIDs are shown; text is replaced by its length; values of sensitive-looking columns
are replaced entirely. A run can be started without samples. The evidence report is Markdown.

## Permissions

| Permission | Roles |
|---|---|
| `contract.read` | viewer and above |
| `contract.write`, `contract.run` | analyst and above |

Running against a production connection also needs an administrator.

## Limitations

- Contracts in one run execute one after another, not in one consistent snapshot, so concurrent
  writes can make results disagree with each other.
- Queries scan the tables they check and may be heavy. They are bounded by the connection's
  statement timeout and `DBCL_CONTRACT_RUN_TIMEOUT_S`; a contract that does not finish is
  reported as an error.
- Cancellation and the run time limit take effect between contracts.
- Numeric identifiers and dates appear in samples, and can be personal data.
- `unique` counts every row of each duplicated group, and its samples are the duplicated values.
- One table per contract (plus the referenced table); no joins or aggregated invariants such as
  "order total equals the sum of its items".
- Runs are started by hand or through the API; there is no schedule or CI gate yet.
