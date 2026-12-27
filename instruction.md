You are tasked with completing an expert-level **Deterministic Serializable Optimistic Software Transactional Memory (STM)** runtime in `/app/engine.py`.

### Context
`/app` has been initialized with the starter skeleton:
- `/app/engine.py`: deterministic step-based `TVar` runtime skeleton with CLI (`python3 engine.py <input.json>`), Python API (`run(workload: dict) -> dict`), and JSON expression evaluator.
- `/app/sample.json`: sample workload.
- `/app/test_base.py`: 7 baseline uncontended tests that currently pass.

### Required Features to Implement in `/app/engine.py`
Use **Python 3.9+ standard library only** (zero third-party imports, strictly deterministic):

1. **Read/Write-Set Isolation, Atomicity & Strict Opacity**:
   - Buffer all writes per attempt with Read-Your-Own-Writes (RYOW) and deep-copy isolation.
   - Validate the transaction's entire `read_set` against current `TVar` versions on **every global read** (strict opacity, preventing torn reads, division-by-zero, or ABA anomalies in doomed attempts) AND at commit time.
   - Apply writes and increment `TVar` versions atomically on commit.
2. **Conflict Detection & Zero-Side-Effect Rollback**:
   - Prevent lost updates and write-skew across concurrent transactions.
   - Buffer `emit` events per attempt and flush them strictly on commit (tagged with `commit_seq` and `tick`).
   - Guarantee zero leaked TVar mutations or events on conflict retries, explicit `abort`, failed `assert`, or mid-flight cancellation.
3. **Anti-Starvation Contention Management**:
   - Under heavy contention, escalate ready transactions whose `conflict_retries >= starvation_threshold` into deterministic exclusive reservation (prioritized by `(-priority, submit_at, tx_id)`), guaranteeing bounded-retry progress without violating serializability.
   - Immediately release any held reservation on commit, abort, `retry()` park, cancellation, or deadline expiry.
4. **Blocking `retry()` & Composable `or_else(first, second)`**:
   - On top-level `retry()`, validate `read_set` BEFORE parking: if already stale, immediately abort attempt, increment `stale_retries`, and re-enqueue without parking (preventing lost wakeups).
   - Otherwise subscribe to all TVars in `read_set` and park; on commit of any written TVar, wake subscribed waiters and atomically unsubscribe each woken waiter from **all** of its watched TVars.
   - Support arbitrarily nested `or_else(first, second)`: checkpoint `(write_set, emit_buf, locals)` before `first`; if `first` calls `retry()`, restore the checkpoint (preserving outer tentative writes/emits while discarding `first`'s) and **retain `first`'s `read_set`** so commit validation and union waitlists include both branches. Explicit `abort`/`assert` and opacity conflicts must propagate rather than falling back to `second`.
5. **Wait-Queue Cancellation & Deadline Cleanup**:
   - At the start of each tick, process arrivals (`submit_at == tick`), cancellations (`tick >= cancel_at` -> `"cancelled"`), and deadlines (`tick >= deadline` -> `"timed_out"`).
   - Cleanly remove cancelled/expired transactions from every TVar watchlist (preserving sibling waiters), discard tentative state, and release reservations with zero dangling watchers and zero ghost wakeups.

### Verification
- All tests in `/app/test_base.py` must continue to pass (`python3 -m unittest /app/test_base.py -v`).
- Your implementation will be evaluated offline against an independent formal specification oracle checking strict serializability, strict opacity, anti-starvation progress, `retry()`/`or_else()` union semantics, cancellation hygiene, and determinism.
