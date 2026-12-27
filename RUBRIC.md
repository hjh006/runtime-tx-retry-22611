# Grading Rubric (`runtime-tx-retry-22611`)

## Score Composition

Evaluation is performed offline by `tests/runner.py` using the 100% independent formal oracle in `tests/oracle.py` across **40 deterministic scenarios** plus the 7 baseline tests (`starter/test_base.py`) and determinism check.

| Category | Case Count | Weight | Focus |
| --- | ---: | ---: | --- |
| `core` | 16 | 55% | Read/write-set isolation & atomicity, lost-update & write-skew prevention, strict opacity (transfer invariant & division guard), abort/assert rollback of writes & emits, conflict-retry emit deduplication, anti-starvation under writer storm & symmetric livelock, blocking `retry()`, stale-readset pre-park retry, `or_else` rollback & union wakeup, multi-TVar waiter cancellation cleanup. |
| `edge` | 18 | 35% | 3-way left/right nested `or_else`, outer tentative write/emit/local preservation across `or_else` rollback, exception propagation out of `or_else`, commit-time & stale-retry validation of retained `first` read-set, ABA version-bump opacity, RYOW conflict preservation, blind-write & disjoint snapshot extension (zero spurious aborts), sibling-preserving waiter cancellation, mid-flight & pre-submit cancellation, deadline expiry cleanup, reservation release on `retry()` & `cancel_at`, empty read-set `retry()`, end-to-end bounded channel pipeline. |
| `legacy` | 6 | 10% | Uncontended single/sequential transaction compatibility, list helpers, read-only version preservation, single-tx RYOW, and direct `or_else` first-branch success. |
| **Total** | **40** | **100%** | — |

## Pass Criteria

A candidate **PASSES** if and only if:
1. `starter/test_base.py` passes **100% (7/7)**.
2. All hidden test cases pass **100% (40/40)** (`weighted_score == 100.0%`, or above `pass_threshold` with zero blockers per Harbor binary reward `1.0` iff `40/40` and `0` blockers).
3. **Zero blocking violations** (`blockers == []`; see `BLOCKING.md`).
4. **Strict determinism** passes (repeated execution of `edge_18_multi_item_bounded_channel_pipeline` yields byte-identical canonical JSON).

## Capability Mapping

1. **Read/Write-Set Atomicity & Strict Opacity** (`core_01`–`core_05`, `edge_07`–`edge_10`)
2. **Conflict Detection & Zero-Side-Effect Rollback** (`core_06`–`core_08`, `edge_03`, `edge_04`, `edge_12`)
3. **Anti-Starvation Contention Progress** (`core_09`, `core_10`, `edge_15`, `edge_16`)
4. **Blocking `retry()` & Composable `or_else()`** (`core_11`–`core_15`, `edge_01`–`edge_06`, `edge_17`, `edge_18`)
5. **Cancellation & Wait-Queue Cleanup** (`core_16`, `edge_11`–`edge_14`, `edge_16`–`edge_18`)
