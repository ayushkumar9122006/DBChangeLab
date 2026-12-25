# Deployment risk

**Deployment Risk** turns an analysed change (from the Change Impact Lab) into one verdict with
its reasons. It reads only what DBChangeLab has already stored; it runs nothing and contacts no
database. Each assessment is kept, so the prediction can later be compared with what happened.

## Verdict

| Verdict | When (the first that applies) |
|---|---|
| block | A critical finding; the change fails or breaks a query on a copy; no rollout order without a breaking issue; the latest contract run blocks; or writes are blocked longer than your limit even in the best case |
| inconclusive | Required evidence is missing, an analysis check did not run, a duration is unknown, or an experiment or contract run was inconclusive |
| warning | High or medium findings, compatibility issues, contract warnings, a slower query, a failed rehearsal, or writes possibly blocked over your limit (5 s without one) |
| pass | None of the above |

Required by default: application impact, workload statistics, a compatibility report and a
data contract run. An experiment and a rehearsal can be required too. Missing evidence is
listed even when it is not required.

## Which evidence counts

| Evidence | Matched by |
|---|---|
| Table sizes and rows | the snapshot the analysis used |
| Workload statistics | the latest capture of the connection |
| Data contracts | the latest run on the connection |
| Compatibility | the latest report on the connection for the same content |
| Experiments, rehearsals | runs on the connection of the **same statements** (layout, comments and keyword case ignored) |

For a migration file from a repository, an experiment or rehearsal counts only if its text is
identical to the file.

## Durations

A statement that an experiment ran shows the measured time up to three times that, since the
copy is idle. Otherwise data-dependent work is table size divided by assumed throughput:

| Work | Assumed |
|---|---|
| scan | 50–500 MB/s |
| table rewrite, index build | 10–100 MB/s |
| updates and deletes | from 5 000 rows/s; the filter is not evaluated |

These are assumptions, not measurements of your hardware. Catalogue-only changes are shown as
0–1 s. Where the size or the behaviour is unknown, the duration is unknown, never zero. None of
the figures include waiting for locks.

## Confidence

- **high**: nothing data-dependent rests on an assumption, with workload and experiment.
- **medium**: assumed throughput, no workload, or no experiment.
- **low**: an incomplete analysis or an unknown duration.

## Limitations

- CPU, memory, connections, replication lag and error rates are not estimated.
- Extra disk is a rough bound from table size.
- SQLite has no per-table sizes; the database file is used as an upper bound.
- Workload exposure matches tables by name and uses average call rates, not peaks.
- Evidence is not expired by age; its date is shown with the assessment.
- Policies are chosen per assessment; there are no stored team policies yet.
