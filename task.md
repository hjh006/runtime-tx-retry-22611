# Task Specification: Deterministic Optimistic STM Runtime (`runtime-tx-retry-22611`)

## Goal

Implement a complete, deterministic, serializable **Optimistic Software Transactional Memory (STM)** runtime in `engine.py` using only the Python 3.9+ standard library (`from __future__ import annotations`, zero external packages).

`starter/engine.py` provides the CLI entrypoint (`python3 engine.py <workload.json>`), the Python API (`run(workload: dict) -> dict`), the pure JSON expression evaluator (`eval_expr`), and a naive sequential stepper that passes the 7 baseline uncontended tests in `starter/test_base.py`.

You must upgrade `engine.py` so that all 5 expert STM capabilities operate deterministically, satisfy formal **Strict Serializability** and **Strict Opacity**, pass all baseline tests without regression, and pass the hidden 40-scenario conformance & stress suite verified by an independent oracle.

---

## Input Workload Schema

```json
{
  "vars": { "<tvar_name>": <json_value>, ... },
  "config": {
    "max_ticks": 500,
    "quantum": 1,
    "starvation_threshold": 3
  },
  "transactions": [
    {
      "id": "<unique_tx_id>",
      "submit_at": 0,
      "cancel_at": null,
      "deadline": null,
      "priority": 0,
      "ops": [ ... ]
    }
  ]
}
```

### Instruction Set (`ops`)

Each instruction executes in 1 step; once a transaction's instruction stack becomes empty, the following step attempts an atomic commit.

| `op` | Fields | Semantics |
| --- | --- | --- |
| `read` | `var`, `into` | Read TVar `var` into local register `into`. If `var` is in current `write_set`, read from `write_set` (RYOW). Otherwise validate existing `read_set` first (strict opacity!), then read current committed `TVar`, record version in `read_set`, and log an observation. |
| `write` | `var`, `val` | Evaluate `val` and buffer into current attempt's `write_set[var]` (deep-copied; never mutates global TVars prior to commit). |
| `set` | `into`, `val` | Evaluate `val` and store in local register `into`. |
| `noop` | — | Consumes 1 step without touching TVars. |
| `emit` | `event`, `data` | Evaluate `data` (default `{}`) and buffer event for flush strictly on atomic commit. |
| `assert` | `cond`, `msg` | If `cond` evaluates falsy, explicitly abort the transaction (`status = "aborted"`, `abort_reason = msg`), discarding all tentative state. Propagates out of `or_else`. |
| `abort` | `reason` | Explicitly abort the transaction (`status = "aborted"`, `abort_reason = reason`), discarding all tentative state. Propagates out of `or_else`. |
| `if` | `cond`, `then`, `else` | Evaluate `cond` and push the chosen instruction list onto the control stack. |
| `or_else` | `first`, `second` | Checkpoint `(write_set, emit_buf, locals)` (NOT `read_set`) and execute `first`. If `first` completes normally, skip `second`. If `first` hits `retry`, restore checkpoint while retaining `read_set` and execute `second`. If `second` also hits `retry`, propagate `retry` outward with the accumulated union `read_set`. Explicit `abort`/`assert` and opacity conflicts never fall back to `second`. |
| `retry` | — | Inside `or_else`'s `first` branch: restore checkpoint, retain `read_set`, enter `second`. At top level: validate `read_set` first! If stale, discard attempt, increment `stale_retries`, and immediately re-enqueue without parking (preventing lost wakeups). If valid, discard tentative writes/emits, release any reservation, subscribe to every TVar in `sorted(read_set.keys())`, set status `"waiting"`, and increment `parks`. |

### Expression Language (`eval_expr`)
- Literals: `int`, `float`, `bool`, `None`, non-`$` `str`, `dict` (recursively evaluated).
- Register references: `"$reg"` loads a deep copy of `locals["reg"]`.
- Prefix lists `["op", ...]`: `+`, `-`, `*`, `//`, `%`, `==`, `!=`, `<`, `<=`, `>`, `>=`, `and`, `or`, `not`, `min`, `max`, `abs`, `len`, `lit`, `list`, `concat`, `head`, `tail`, `append`.

---

## Tick Lifecycle & Scheduling Contract

For `tick = 0, 1, ..., max_ticks - 1`:

1. **Submissions**: Transactions with `status == "pending"` and `submit_at == tick` become `"ready"` and are appended to `ready_queue` sorted by `(-priority, tx_id)`.
2. **Cancellations**: Non-terminal transactions with `cancel_at is not None and tick >= cancel_at` transition to `"cancelled"` (`terminal_tick = tick`), discarding tentative buffers, unsubscribing from all TVar watchlists, removing from `ready_queue`, and releasing any contention reservation.
3. **Deadlines**: Non-terminal transactions with `deadline is not None and tick >= deadline` transition to `"timed_out"` (`terminal_tick = tick`) with identical full cleanup.
4. **Selection**:
   - If a transaction holds the contention reservation (`reserved_tx_id`), step it exclusively.
   - Else if any ready transaction has `conflict_retries >= starvation_threshold`, grant `reserved_tx_id` to the candidate minimizing `(-priority, submit_at, tx_id)` and step it.
   - Else pop the front transaction from `ready_queue` (FIFO round-robin).
5. **Step**: Execute up to `quantum` steps. If still `"running"` and not holding the reservation, return to `"ready"` at the tail of `ready_queue`.
6. **Quiescence**: Stop early once there is no reserved tx, `ready_queue` is empty, and no future `submit_at`, `cancel_at`, or `deadline` exists for any non-terminal transaction.

---

## Required Output Schema

`run(workload)` must return a JSON-serializable `dict` with keys:

- `vars`: `{var: final_committed_value}`
- `versions`: `{var: final_version_int}` (starts at `0`, `+1` per committed tx writing `var`)
- `events`: `[{"tx_id", "event", "data", "commit_seq", "tick"}, ...]` (committed events only, in commit order)
- `transactions`: `{tx_id: {"status", "attempts", "conflict_retries", "parks", "stale_retries", "commit_seq", "commit_tick", "terminal_tick", "abort_reason", "read_set", "write_set", "observations"}}`
  - `status` in `{"committed", "aborted", "cancelled", "timed_out", "waiting", "incomplete"}`
  - Each `observations` entry: `{"attempt": int, "var": str, "value": Any, "version": int | None, "source": "tvar" | "write_set", "tick": int}`
- `commits`: `[{"commit_seq", "tx_id", "tick", "reads", "writes", "new_versions"}, ...]`
- `watchlists`: `{var: [waiting_tx_id, ...]}`
- `stats`: `{"ticks", "committed", "aborted", "cancelled", "timed_out", "total_conflict_retries", "total_parks", "total_stale_retries", "ghost_wakeups", "active_watchers_at_end", "dangling_watchers"}`
