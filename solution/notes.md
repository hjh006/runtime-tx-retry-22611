# Reference Solution Architecture Notes (`runtime-tx-retry-22611`)

## Overview

`solution/engine.py` upgrades the deterministic step-based skeleton in `starter/engine.py` into a full **Serializable Optimistic Software Transactional Memory (STM)** runtime with strict opacity, anti-starvation contention management, composable `retry()`/`or_else()`, and leak-free waiter cancellation.

## Key Design Decisions

### 1. Read/Write-Set Isolation, RYOW & Strict Opacity
- Every transaction attempt maintains isolated per-attempt `read_set: dict[str, int]`, `write_set: dict[str, Any]`, `emit_buf: list[dict]`, and `locals: dict[str, Any]`.
- Writes never mutate global `TVar` instances until `_commit_tx` succeeds; reads first check `tx.write_set` (Read-Your-Own-Writes with `copy.deepcopy` to prevent aliasing).
- **Opacity Proof Sketch**: On every global read of TVar `x` (not in `write_set`), `_validate_read_set(tx)` checks that every `(k, v)` already in `tx.read_set` still equals `self.tvars[k].version`. Because commits atomically apply all writes and bump versions in a single tick step, if all prior reads remain valid at the exact moment `x` is read, then `read_set ∪ {x}` simultaneously existed in the current global atomic snapshot. Any mismatch triggers immediate `_conflict_abort(tx)` before returning `x` to user code, preventing torn reads, division-by-zero crashes, or ABA anomalies.

### 2. Zero-Side-Effect Rollback
- Both TVar writes (`write_set`) and event emissions (`emit_buf`) are strictly buffered per attempt and flushed only in `_commit_tx` after full `read_set` validation succeeds.
- Conflict aborts, explicit `abort`, failed `assert`, mid-flight cancellations, and deadline expirations all route through `_reset_attempt_buffers` / `_terminate_tx`, ensuring zero leaked state or duplicate emitted events.

### 3. Anti-Starvation Contention Management
- Under normal load, ready transactions interleave via fair round-robin (`quantum` steps per turn), genuinely exercising optimistic concurrency.
- Once a transaction reaches `conflict_retries >= starvation_threshold`, `_select_next_tx` grants it an exclusive contention reservation (`reserved_tx_id`), choosing among eligible escalated transactions by `(-priority, submit_at, tx_id)`.
- Because every DSL program is acyclic and finite, a reserved transaction completes in `O(|ops|)` ticks and releases `reserved_tx_id` immediately upon commit, abort, `retry()` park, cancellation, or deadline expiry. Releasing on `retry()` and cancellation is essential to prevent reservation deadlocks.

### 4. Blocking `retry()` & Composable `or_else(first, second)`
- Entering `or_else` pushes an `OrElseFrame(phase="first", second_ops, checkpoint)` capturing deep copies of `(write_set, emit_buf, locals)` — deliberately **excluding** `read_set`.
- If `first` completes normally, `_trim_stack` pops `OrElseFrame` and skips `second`.
- If `first` hits `retry`, `_handle_retry` restores `(write_set, emit_buf, locals)` from the checkpoint (preserving outer writes/emits while discarding `first`'s tentative mutations), retains `tx.read_set`, flips `phase = "second"`, and pushes `second_ops`.
- Explicit `abort` and failed `assert` call `_terminate_tx` directly rather than unwinding `OrElseFrame`, matching canonical STM exception propagation semantics.
- At top-level `retry`, `_validate_read_set` runs **before** parking: if any variable in the accumulated (union) `read_set` already changed version, the transaction immediately re-enqueues (`stale_retries += 1`) rather than sleeping forever on a lost wakeup. Otherwise it subscribes to every TVar in `sorted(tx.read_set.keys())` and parks.

### 5. Cancellation & Wait-Queue Cleanup
- At the start of every tick (`_process_tick_events`), submissions (`submit_at == tick`), cancellations (`tick >= cancel_at`), and deadlines (`tick >= deadline`) are processed deterministically.
- `_terminate_tx` atomically discards tentative buffers, calls `_unsubscribe_all(tx)` to remove `tx.tx_id` from every TVar in `tx.watched_vars` (without touching sibling waiters), removes it from `ready_queue`, and releases `reserved_tx_id`.
- On commit, `_wake_waiters` wakes every distinct waiter across all written TVars and immediately calls `_unsubscribe_all` on each woken waiter, guaranteeing zero dangling subscriptions and zero ghost wakeups.
