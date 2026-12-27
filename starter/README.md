# Starter Kit — Deterministic Optimistic STM Runtime (`runtime-tx-retry-22611`)

This starter directory contains the baseline deterministic step-based runtime skeleton (`engine.py`), a sample workload (`sample.json`), and a base test suite (`test_base.py`) covering uncontended single-transaction and sequential execution.

## Quick Run

```bash
python3 engine.py sample.json
python3 -m unittest test_base.py -v
```

## Missing Expert Features to Implement in `engine.py`

1. **Read/Write-Set Isolation, Atomicity & Opacity**:
   - Buffer writes per attempt (supporting Read-Your-Own-Writes) instead of mutating TVars in-place.
   - Validate all previously read TVar versions on **every global read** (strict opacity) as well as at commit time.
   - Commit all buffered writes and bump TVar versions atomically.
2. **Conflict Detection & Zero-Side-Effect Rollback**:
   - Detect read-write conflicts and write-skew; buffer `emit` events per attempt and flush strictly on commit.
   - Ensure zero leaked writes or events on conflict retries, explicit `abort`, failed `assert`, or mid-flight cancellation.
3. **Anti-Starvation Contention Management**:
   - Escalate transactions whose `conflict_retries >= starvation_threshold` into deterministic contention reservation so long multi-TVar transactions commit within bounded retries under writer storms without breaking serializability.
   - Release reservations immediately on commit, abort, `retry()` park, cancellation, or deadline expiry.
4. **Blocking `retry()` & Composable `or_else(first, second)`**:
   - Validate `read_set` before parking on top-level `retry()` (immediately re-run if already stale to prevent lost wakeups).
   - Unsubscribe woken transactions from **all** TVars in their watched set upon wakeup.
   - Implement arbitrarily nested `or_else` with checkpoint/rollback of `first`'s writes/emits/locals while retaining the union of `first` and `second` read-sets for validation and wakeup.
   - Propagate explicit `abort`/`assert` exceptions out of `or_else` (never fall back to `second`).
5. **Cancellation & Wait-Queue Cleanup**:
   - Process `cancel_at` and `deadline` across all non-terminal states (`pending`, `ready`, `running`, `waiting`).
   - Remove cancelled/expired waiters from every TVar watchlist with zero dangling watchers and zero ghost wakeups.
