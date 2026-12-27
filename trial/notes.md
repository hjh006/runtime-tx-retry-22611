# Engineering Notes — Deterministic Optimistic STM Runtime (`runtime-tx-retry-22611`)

## Summary of Changes (`engine.py`)
Pure Python 3.9+ standard library implementation preserving `eval_expr`, `run`, `main`, and the baseline schema.

1. **Read/Write-Set Isolation, RYOW & Strict Opacity**:
   - Writes are buffered in per-attempt `tx.write_set` (deep-copied) and never mutate `TVar.value` until atomic commit.
   - `read` checks `var in tx.write_set` first (handles falsy values like `None`, `False`, `0`, `""`, `[]`), returning a deep copy with `version=None, source="write_set"` without mutating `read_set`.
   - Global `read` validates the entire existing `read_set` against committed `TVar.version` values before reading the target `TVar` or logging an observation; any mismatch immediately rolls back the attempt, increments `conflict_retries`, and re-enqueues (strict opacity).

2. **Conflict Detection, Atomic Commit & Zero-Side-Effect Rollback**:
   - `emit` buffers events in per-attempt `tx.emit_buf` and flushes them in emission order only upon a validated atomic commit (`commit_seq` and commit `tick` assigned at flush).
   - Commit validates `read_set`, atomically applies sorted `write_set` updates, increments each written TVar's `version` by `1` (including silent writes), leaves versions untouched for read-only commits, and wakes waiters on written TVars.
   - Conflict retries, explicit `abort`, failed `assert`, cancellations, and deadlines all clear tentative buffers with zero leaked writes or events.

3. **Anti-Starvation Contention Management**:
   - Tracks a single `reserved_tx_id`. When unheld and any ready transaction has `conflict_retries >= starvation_threshold`, grants the reservation to the candidate minimizing `(-priority, submit_at, tx_id)`, removes it from `ready_queue`, and steps it exclusively across ticks until completion.
   - Releases the reservation on commit, abort, top-level `retry()` park, cancellation, or deadline expiry.

4. **Blocking `retry()` & Composable `or_else`**:
   - Added `Checkpoint(write_set, emit_buf, locals)` attached to `Frame` entries pushed for `or_else`'s `first` branch (`is_or_else_first=True`).
   - `retry` unwinds the control stack to the innermost `or_else` `first` frame, restores the deep-copied checkpoint while retaining the accumulated `read_set`, and pushes `second` (if non-empty). Explicit `abort`/`assert` and opacity conflicts bypass `or_else` unwinding entirely.
   - Top-level `retry` validates `read_set` first: if stale, discards the attempt, increments `stale_retries`, and re-enqueues without parking; if valid, discards tentative writes/emits, releases any reservation, increments `parks`, and subscribes to `sorted(read_set.keys())`.
   - Waking a waiter collects a deduplicated set across all written TVars, orders wakeups deterministically by `(-priority, tx_id)`, unsubscribes each waiter from all TVars in its `watched_vars`, and enqueues it as `"ready"`.

5. **Tick Lifecycle, Cancellation, Deadlines & Quiescence**:
   - Enforces the 6-phase tick contract: submissions (`(-priority, tx_id)`), cancellations (`tick >= cancel_at`), deadlines (`tick >= deadline`), selection (reservation / starved escalation / FIFO), quantum stepping, and quiescence check (including active `reserved_tx_id`).
   - Termination across `pending`, `ready`, `running`, and `waiting` states clears attempt buffers, unsubscribes from all watchlists, removes from `ready_queue`, and releases any held reservation to ensure zero dangling watchers and zero ghost wakeups.

## Subtle Design Choices
- `or_else` with an empty `first` branch completes immediately and skips `second`; with an empty `second` branch after `first` retries, the checkpoint is restored while retaining `read_set` and execution continues after `or_else`.
- `observations` is append-only per attempt so the opacity verifier can inspect every attempt's global read prefix, including rolled-back `first` branches and terminal aborted/cancelled attempts.
- Inner `retry` inside `or_else.first` does not eagerly validate `read_set`, delegating validation to the next global read, commit, or top-level `retry` as specified so `stale_retries` is accurately triggered when both branches retry on a stale read-set.
