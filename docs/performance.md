# Concurrent prescription benchmark

Ran locally on Windows with PostgreSQL 18 and an Intel Core i3-1115G4. The disposable database contained 20,003 patients, 45,004 prescriptions and 135,005 prescription items before measurement. Synthetic history was loaded before timing. Both safety triggers and audit triggers ran during measurement.

The benchmark timed 400 committed orders across eight doctor connections. Connections reused established sessions and contended over 16 patients. Each timed order included the header, single item, safety processing and commit.

| Percentile | Time (ms) |
|---|---:|
| p50 | 265.003 |
| p95 | 438.382 |
| p99 | 615.787 |
| Maximum | 815.820 |

An `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` of one item insert recorded 33 shared-buffer hits and 3 reads. PostgreSQL reported 159.744 ms for the original safety trigger, 12.626 ms for the additional dose and duplicate-therapy checks, and 0.263 ms for the audit trigger on the item. The explain statement ran in a rolled-back transaction.

This workload met the local one-second p99 target. The timing applies to this dataset, hardware, catalogue size and query mix. More concurrent orders, larger or denser rulesets, and network round trips can change the result.

To repeat, configure a freshly seeded and migrated database named `ms_benchmark*`, provide a database-owner connection and doctor service credential, then run `python -m tools.concurrent_benchmark`. The benchmark writes synthetic data to that database.
