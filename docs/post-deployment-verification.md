# Post-deployment verification

After a change is deployed, this compares what happened with the state before it and with what
the [risk assessment](deployment-risk.md) predicted. It only reads captures DBChangeLab has
stored. It changes and rolls back nothing.

## Steps

1. **Before deploying**, take a schema snapshot, a workload capture and a data contract run of
   the connection.
2. In **Post-Deployment Verification**, choose the risk assessment, approve the change and record
   it. The latest captures become the baseline. A blocked change needs an explicit override.
3. Deploy the change with your own tools.
4. Take a new snapshot, workload capture and contract run.
5. Enter when you deployed (and, if you know them, the duration and error rates) and check.

Every check is kept, so you can repeat steps 4 and 5 to monitor. Nothing is scheduled.
Creating and checking need the maintainer role or above.

## What is compared

| Check | How |
|---|---|
| Change applied | Each statement is looked for in the new snapshot: tables, columns, types, nullability, named indexes and constraints |
| Unexpected changes | Differences between the two snapshots that no statement explains |
| Query latency | Mean per query before, against the mean of the calls made between the two captures (at least 5); regressed or improved at 1.5 times and 1 ms |
| Contracts | Results of the two runs; a contract that held and is now violated |
| Error rate | Only the figures you enter |
| Prediction | Your reported duration against the predicted range |

## Outcome

**fail**: a statement is not visible, a contract is newly violated, or the reported error rate
rose. **inconclusive**: a capture is missing, a statement cannot be confirmed from a schema
(data changes, unnamed objects), a contract could not run, or no query had enough calls.
**warning**: a query became slower, the schema changed unexpectedly or the deployment exceeded
the predicted time. **pass**: none of these.

## Limitations

- A pass covers only the checks above. Error rates, locks and resource use during the
  deployment are not measured.
- The baseline is whatever was captured last; take it shortly before deploying. Changes others
  make between the captures show as unexpected.
- Query statistics need the engine's statistics to be enabled (for PostgreSQL,
  `pg_stat_statements`). Latency also moves with traffic and data, not only with the change.
- A statistics reset between the captures is detected only when a call count falls.
- Snapshots do not record everything (for example grants).
- Predictions and outcomes are stored but not yet used to improve later estimates.
