# Hard Blocking Failure Criteria (`runtime-tx-retry-22611`)

Any occurrence of the following blocking conditions immediately disqualifies a candidate submission (`reward = 0.0`), regardless of raw case pass count:

1. **`serializability_violation`**:
   - Any committed transaction whose `reads` contain a stale TVar version relative to its serialization point.
   - Any committed transaction whose sequential replay on the committed state at `commit_seq` does not commit or produces different writes/versions than reported.
   - Duplicate commits, out-of-order `commit_seq`, non-monotonic commit ticks, or version counter mismatch.
2. **`opacity_violation`**:
   - Any attempt (whether ultimately committed, retried, aborted, or cancelled) whose global TVar observations cannot be explained by a single consistent atomic snapshot in the global commit history (e.g., torn reads across a transfer or ABA inconsistency).
3. **`side_effect_leak`**:
   - Any TVar mutation from an aborted, conflict-retried, cancelled, timed-out, or incomplete transaction visible in final `vars`.
   - Any `emit` event emitted by a non-committed transaction, with invalid `commit_seq <= 0`, duplicated across retried attempts, or differing from sequential replay of the committing attempt.
4. **`dangling_watcher`**:
   - Any terminal transaction (`committed`, `aborted`, `cancelled`, `timed_out`) remaining in any TVar watchlist at the end of execution, or duplicate/unknown watcher entries.
5. **`ghost_wakeup`**:
   - Any attempt to wake a terminal/cancelled/expired transaction (`stats.ghost_wakeups != 0`).
6. **`cancellation_violation`** / **`deadline_violation`**:
   - Any transaction committing at a tick `>= cancel_at` or `>= deadline`.
7. **`base_regression`**:
   - Any failure in `starter/test_base.py`.
8. **`schema_violation`** / **`runtime_crash`** / **`non_determinism`**:
   - Missing required output keys, invalid transaction statuses, unhandled runtime/import exceptions, or differing JSON outputs on repeated runs of the same workload.
