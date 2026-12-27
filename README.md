# Deterministic Optimistic STM Runtime (`runtime-tx-retry-22611`)

ClawHunt **B6 Feature Implementation** benchmark repository (Order **#22611** — *Concurrency Runtime · Feature Implementation · Expert*).

## Overview

This benchmark evaluates an AI agent's ability to evolve a deterministic cooperative step-based transactional variable (`TVar`) runtime skeleton into an expert-level **Serializable Optimistic Software Transactional Memory (STM)** engine in pure Python 3.9+ standard library.

The required feature set covers five foundational concurrency-runtime capabilities:

1. **Read/Write-Set Isolation, Atomicity & Strict Opacity** — per-attempt write buffering (Read-Your-Own-Writes), versioned read-set validation on *every* global read (strict opacity preventing torn reads, invariant asserts, or division-by-zero in doomed attempts), and all-or-nothing atomic commits.
2. **Conflict Detection & Zero-Side-Effect Rollback** — write-skew and read-write conflict detection; per-attempt `emit` log buffering flushed strictly on commit so aborts, conflicts, assertions, and cancellations leak zero TVar mutations or events.
3. **Anti-Starvation Contention Management** — deterministic retry-count escalation (`conflict_retries >= starvation_threshold`) to exclusive contention reservation, guaranteeing bounded-retry progress for long multi-TVar transactions under writer storms while releasing reservations immediately on commit, abort, `retry()` park, cancellation, or deadline expiry.
4. **Blocking `retry()` & Composable `or_else(first, second)`** — pre-park stale read-set validation (preventing lost wakeups), atomic multi-TVar subscription and full unsubscribe on wakeup, arbitrarily nested `or_else` with checkpoint rollback of `first`'s writes/emits/locals, union read-set preservation across branches, and exception (`abort`/`assert`) propagation without fallback.
5. **Cancellation & Wait-Queue Cleanup** — deterministic handling of `cancel_at` and `deadline` across all states (`pending`, `ready`, `running`, `waiting`), removing cancelled/expired waiters cleanly from all TVar watchlists with zero dangling watchers, zero ghost wakeups, and zero interference with sibling waiters.

## Quick Verification

```bash
python3 verify.py --all --skip-frozen
python3 verify.py --list
python3 verify.py --candidate solution
python3 verify.py --case core_04_opacity_transfer_invariant --candidate solution
```

## Directory Layout

```text
runtime-tx-retry-22611/
├── README.md                  # Benchmark overview & quickstart
├── task.md                    # Complete technical specification & DSL contract
├── instruction.md             # Harbor agent prompt
├── task.toml                  # Harbor task metadata
├── ENVIRONMENT.md             # Platform & Python runtime requirements
├── RUBRIC.md                  # Weighted grading rubric
├── BLOCKING.md                # Hard blocking failure definitions
├── SOURCES.md                 # Provenance, synthetic data attestation & MIT + AI grant
├── verify.py                  # Master offline verifier (starter, solution, mutant, trial)
├── environment/
│   └── Dockerfile             # Harbor container definition (pure Python stdlib)
├── starter/
│   ├── README.md              # Starter guide & TODO checklist
│   ├── SEED.txt               # Deterministic seed identifier
│   ├── sample.json            # Sample transactional workload
│   ├── engine.py              # Baseline skeleton (missing expert STM features)
│   └── test_base.py           # 7 baseline uncontended tests (pass on starter & solution)
├── solution/
│   ├── engine.py              # Complete reference STM implementation
│   ├── test.py                # 18 targeted unit & integration tests
│   ├── notes.md               # Architecture notes & opacity proof sketch
│   ├── answer.patch           # Unified diff from starter/engine.py -> solution/engine.py
│   ├── solve.sh               # Harbor reference solution installer
│   └── review.json            # Verified benchmark audit summary
└── tests/
    ├── oracle.py              # 100% independent serializability, opacity & invariant oracle
    ├── cases.py               # 40 deterministic scenarios (16 core, 18 edge, 6 legacy)
    ├── mutation.json          # Single subtle STM fault patch for mutation-kill check
    ├── weights.json           # Category weights & blocking conditions
    ├── runner.py              # Candidate evaluation harness
    └── test.sh                # Harbor verifier entrypoint
```
