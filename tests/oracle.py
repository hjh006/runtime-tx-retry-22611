from __future__ import annotations

import copy
import operator
from collections import Counter, defaultdict
from typing import Any, Callable, Dict, List, Optional, Tuple


TERMINAL_STATUSES = {"committed", "aborted", "cancelled", "timed_out"}
VALID_STATUSES = TERMINAL_STATUSES | {"waiting", "incomplete"}

_BIN_OPS: Dict[str, Callable[[Any, Any], Any]] = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "//": operator.floordiv,
    "%": operator.mod,
}


def _eval_oracle_expr(expr: Any, env: Dict[str, Any]) -> Any:
    """Independent pure expression evaluator for sequential specification replay."""
    if isinstance(expr, str):
        if expr.startswith("$"):
            return copy.deepcopy(env[expr[1:]])
        return expr
    if isinstance(expr, (int, float, bool)) or expr is None:
        return expr
    if isinstance(expr, dict):
        return {k: _eval_oracle_expr(v, env) for k, v in expr.items()}
    if isinstance(expr, list):
        if not expr:
            return []
        op, args = expr[0], expr[1:]
        if op == "lit":
            return copy.deepcopy(args[0]) if args else None
        if op == "list":
            return [_eval_oracle_expr(a, env) for a in args]
        if op == "and":
            return all(_eval_oracle_expr(a, env) for a in args)
        if op == "or":
            return any(_eval_oracle_expr(a, env) for a in args)
        if op == "not":
            return not bool(_eval_oracle_expr(args[0], env))

        vals = [_eval_oracle_expr(a, env) for a in args]
        if op in _BIN_OPS:
            return _BIN_OPS[op](vals[0], vals[1])
        if op == "+":
            acc = vals[0]
            for v in vals[1:]:
                acc = acc + v
            return acc
        if op == "-":
            if len(vals) == 1:
                return -vals[0]
            acc = vals[0]
            for v in vals[1:]:
                acc = acc - v
            return acc
        if op == "*":
            acc = vals[0]
            for v in vals[1:]:
                acc = acc * v
            return acc
        if op == "min":
            return min(vals)
        if op == "max":
            return max(vals)
        if op == "abs":
            return abs(vals[0])
        if op == "len":
            return len(vals[0])
        if op == "concat":
            acc = copy.deepcopy(vals[0])
            for v in vals[1:]:
                acc = acc + copy.deepcopy(v)
            return acc
        if op == "head":
            return copy.deepcopy(vals[0][0])
        if op == "tail":
            return copy.deepcopy(vals[0][1:])
        if op == "append":
            return list(copy.deepcopy(vals[0])) + [copy.deepcopy(vals[1])]
        raise ValueError(f"Oracle unknown expr op: {op!r}")
    raise ValueError(f"Oracle unsupported expr: {expr!r}")


class _SeqRetry(Exception):
    pass


class _SeqAbort(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def replay_tx_sequential(
    ops: List[Dict[str, Any]],
    global_state: Dict[str, Any],
) -> Tuple[str, Dict[str, Any], List[Tuple[str, Any]], Optional[str]]:
    """Independently execute a single transaction atomically on `global_state`.

    Returns `(outcome, write_set, emitted_events, abort_reason)` where
    `outcome` is one of `"commit"`, `"retry"`, `"abort"`.
    """
    env: Dict[str, Any] = {}
    writes: Dict[str, Any] = {}
    emits: List[Tuple[str, Any]] = []

    def exec_block(block: List[Dict[str, Any]]) -> None:
        nonlocal env, writes, emits
        for instr in block:
            op = instr["op"]
            if op == "noop":
                continue
            elif op == "set":
                env[instr["into"]] = _eval_oracle_expr(instr["val"], env)
            elif op == "read":
                var = instr["var"]
                if var in writes:
                    env[instr["into"]] = copy.deepcopy(writes[var])
                else:
                    env[instr["into"]] = copy.deepcopy(global_state[var])
            elif op == "write":
                var = instr["var"]
                writes[var] = copy.deepcopy(_eval_oracle_expr(instr["val"], env))
            elif op == "emit":
                data = _eval_oracle_expr(instr.get("data", {}), env)
                emits.append((instr["event"], copy.deepcopy(data)))
            elif op == "assert":
                if not _eval_oracle_expr(instr["cond"], env):
                    raise _SeqAbort(str(instr.get("msg", "assertion failed")))
            elif op == "abort":
                raise _SeqAbort(str(instr.get("reason", "aborted")))
            elif op == "if":
                branch = (
                    instr.get("then", [])
                    if _eval_oracle_expr(instr["cond"], env)
                    else instr.get("else", [])
                )
                exec_block(branch)
            elif op == "retry":
                raise _SeqRetry()
            elif op == "or_else":
                snap_env = copy.deepcopy(env)
                snap_writes = copy.deepcopy(writes)
                snap_emits = copy.deepcopy(emits)
                try:
                    exec_block(instr.get("first", []))
                except _SeqRetry:
                    env = snap_env
                    writes = snap_writes
                    emits = snap_emits
                    exec_block(instr.get("second", []))
            else:
                raise ValueError(f"Oracle unknown instruction: {op!r}")

    try:
        exec_block(ops)
    except _SeqRetry:
        return "retry", {}, [], None
    except _SeqAbort as exc:
        return "abort", {}, [], exc.reason
    return "commit", writes, emits, None


def verify_result(
    workload: Dict[str, Any],
    result: Dict[str, Any],
    expect: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Verify a runtime output independently against formal STM invariants and
    case-level specifications.

    Returns:
        {
            "passed": bool,
            "errors": list[str],
            "blockers": list[str],
        }
    """
    errors: List[str] = []
    blockers: List[str] = []
    expect = expect or {}

    def fail(msg: str, blocker: Optional[str] = None) -> None:
        errors.append(msg)
        if blocker and blocker not in blockers:
            blockers.append(blocker)

    # 1. Schema validation
    required_keys = {"vars", "versions", "events", "transactions", "commits", "watchlists", "stats"}
    if not isinstance(result, dict):
        fail("Result is not a dict", "schema_violation")
        return {"passed": False, "errors": errors, "blockers": blockers}

    missing = required_keys - set(result.keys())
    if missing:
        fail(f"Missing top-level result keys: {sorted(missing)}", "schema_violation")
        return {"passed": False, "errors": errors, "blockers": blockers}

    init_vars = workload.get("vars") or {}
    tx_defs = {str(t["id"]): t for t in (workload.get("transactions") or [])}

    for k in init_vars:
        if k not in result["vars"]:
            fail(f"Missing TVar {k!r} in result['vars']", "schema_violation")
        if k not in result["versions"]:
            fail(f"Missing TVar {k!r} in result['versions']", "schema_violation")
        if k not in result["watchlists"]:
            fail(f"Missing TVar {k!r} in result['watchlists']", "schema_violation")

    for tid in tx_defs:
        if tid not in result["transactions"]:
            fail(f"Missing transaction {tid!r} in result['transactions']", "schema_violation")
        else:
            st = result["transactions"][tid].get("status")
            if st not in VALID_STATUSES:
                fail(f"Transaction {tid!r} has invalid status {st!r}", "schema_violation")

    if errors:
        return {"passed": False, "errors": errors, "blockers": blockers}

    # 2. Event & commit structural checks + Strict Serializability Replay
    commits = result["commits"]
    events = result["events"]
    events_by_seq: Dict[int, List[Dict[str, Any]]] = defaultdict(list)

    last_ev_seq = 0
    for idx, ev in enumerate(events):
        cseq = ev.get("commit_seq")
        etx = ev.get("tx_id")
        if not isinstance(cseq, int) or cseq <= 0:
            fail(
                f"Event #{idx} ({ev!r}) has invalid commit_seq={cseq!r} (uncommitted leak)",
                "side_effect_leak",
            )
            continue
        if etx not in result["transactions"] or result["transactions"][etx]["status"] != "committed":
            fail(
                f"Event #{idx} emitted by non-committed tx {etx!r} (side-effect leak)",
                "side_effect_leak",
            )
            continue
        if cseq < last_ev_seq:
            fail(
                f"Events out of commit_seq order at #{idx}: {cseq} < {last_ev_seq}",
                "serializability_violation",
            )
        last_ev_seq = cseq
        events_by_seq[cseq].append(ev)

    state = copy.deepcopy(init_vars)
    versions = {k: 0 for k in init_vars}
    snapshots: List[Tuple[Dict[str, Any], Dict[str, int]]] = [
        (copy.deepcopy(state), dict(versions))
    ]

    seen_committed_txs = set()
    prev_tick = -1
    for i, c in enumerate(commits, start=1):
        cseq = c.get("commit_seq")
        tid = c.get("tx_id")
        ctick = c.get("tick")
        if cseq != i:
            fail(f"Commit #{i} has commit_seq={cseq}, expected {i}", "serializability_violation")
        if not isinstance(ctick, int) or ctick < prev_tick:
            fail(f"Commit #{i} tick {ctick} < previous {prev_tick}", "serializability_violation")
        else:
            prev_tick = ctick
        if tid not in tx_defs:
            fail(f"Commit #{i} references unknown tx {tid!r}", "serializability_violation")
            continue
        if tid in seen_committed_txs:
            fail(f"Transaction {tid!r} committed more than once", "serializability_violation")
            continue
        seen_committed_txs.add(tid)

        tx_rec = result["transactions"][tid]
        if tx_rec["status"] != "committed" or tx_rec["commit_seq"] != cseq:
            fail(
                f"Commit #{i} disagrees with transaction record for {tid!r}: {tx_rec}",
                "serializability_violation",
            )

        # Verify no stale read-set entries were committed
        for rvar, rver in (c.get("reads") or {}).items():
            if versions.get(rvar) != rver:
                fail(
                    f"Commit #{i} ({tid}) committed stale read {rvar!r}: "
                    f"read version {rver} != snapshot version {versions.get(rvar)}",
                    "serializability_violation",
                )

        # Independently replay transaction sequentially at its serialization point
        outcome, seq_writes, seq_emits, seq_reason = replay_tx_sequential(tx_defs[tid]["ops"], state)
        if outcome != "commit":
            fail(
                f"Commit #{i} ({tid}) is NOT valid at its serialization point: "
                f"sequential replay returned {outcome!r} (reason={seq_reason!r})",
                "serializability_violation",
            )
        else:
            if seq_writes != (c.get("writes") or {}):
                fail(
                    f"Commit #{i} ({tid}) writes {c.get('writes')!r} != "
                    f"serializable replay writes {seq_writes!r}",
                    "serializability_violation",
                )
            actual_emits = [(e["event"], e["data"]) for e in events_by_seq.get(cseq, [])]
            if actual_emits != seq_emits:
                fail(
                    f"Commit #{i} ({tid}) events {actual_emits!r} != "
                    f"serializable replay events {seq_emits!r}",
                    "side_effect_leak",
                )
            # Check that all events under this commit_seq actually belong to tid
            for e in events_by_seq.get(cseq, []):
                if e.get("tx_id") != tid:
                    fail(
                        f"Event at commit_seq={cseq} has tx_id={e.get('tx_id')!r}, expected {tid!r}",
                        "side_effect_leak",
                    )

        # Advance oracle state using reported writes (or seq_writes when matching)
        applied_writes = c.get("writes") or {}
        expected_new_vers: Dict[str, int] = {}
        for wvar, wval in applied_writes.items():
            state[wvar] = copy.deepcopy(wval)
            versions[wvar] = versions.get(wvar, 0) + 1
            expected_new_vers[wvar] = versions[wvar]
        if c.get("new_versions") != expected_new_vers:
            fail(
                f"Commit #{i} ({tid}) new_versions {c.get('new_versions')!r} != {expected_new_vers!r}",
                "serializability_violation",
            )
        snapshots.append((copy.deepcopy(state), dict(versions)))

    # Ensure no committed tx is missing from commits list
    for tid, trec in result["transactions"].items():
        if trec["status"] == "committed" and tid not in seen_committed_txs:
            fail(f"Transaction {tid!r} marked committed but absent from commits", "serializability_violation")

    # Verify final vars & versions match exact replay of committed transactions (zero uncommitted write leak!)
    if state != result["vars"]:
        fail(
            f"Final vars {result['vars']!r} != committed replay state {state!r} (uncommitted write leak)",
            "side_effect_leak",
        )
    if versions != result["versions"]:
        fail(
            f"Final versions {result['versions']!r} != committed replay versions {versions!r}",
            "serializability_violation",
        )

    # Check no extra events exist beyond len(commits)
    for cseq in events_by_seq:
        if cseq > len(commits):
            fail(f"Events found for non-existent commit_seq={cseq}", "side_effect_leak")

    # 3. Formal Opacity Verification across ALL attempts (including aborted/retried/cancelled attempts!)
    for tid, trec in result["transactions"].items():
        obs_by_attempt: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
        for obs in trec.get("observations") or []:
            if obs.get("source") == "tvar":
                obs_by_attempt[int(obs["attempt"])].append(obs)
        for att, reads in obs_by_attempt.items():
            consistent = False
            for snap_vars, snap_vers in snapshots:
                if all(
                    snap_vers.get(r["var"]) == r["version"]
                    and snap_vars.get(r["var"]) == r["value"]
                    for r in reads
                ):
                    consistent = True
                    break
            if not consistent:
                summary = [(r["var"], r["value"], r["version"]) for r in reads]
                fail(
                    f"OPACITY VIOLATION: tx {tid!r} attempt #{att} observed inconsistent "
                    f"snapshot {summary!r} across global commit history",
                    "opacity_violation",
                )

    # 4. Wait-queue, Cancellation, and Deadline Hygiene
    stats = result["stats"]
    if stats.get("ghost_wakeups", 0) != 0:
        fail(f"Ghost wakeups detected: {stats.get('ghost_wakeups')}", "ghost_wakeup")
    if stats.get("dangling_watchers"):
        fail(f"Dangling watchers reported: {stats.get('dangling_watchers')}", "dangling_watcher")

    for var, waiters in result["watchlists"].items():
        if len(waiters) != len(set(waiters)):
            fail(f"Duplicate waiters in watchlist[{var!r}]: {waiters!r}", "dangling_watcher")
        for wid in waiters:
            if wid not in result["transactions"]:
                fail(f"Unknown tx {wid!r} in watchlist[{var!r}]", "dangling_watcher")
            elif result["transactions"][wid]["status"] in TERMINAL_STATUSES:
                fail(
                    f"Dangling watcher: terminal tx {wid!r} "
                    f"(status={result['transactions'][wid]['status']!r}) remains in watchlist[{var!r}]",
                    "dangling_watcher",
                )

    for tid, tdef in tx_defs.items():
        trec = result["transactions"][tid]
        cancel_at = tdef.get("cancel_at")
        deadline = tdef.get("deadline")
        if cancel_at is not None and trec["status"] == "committed":
            if trec["commit_tick"] is None or trec["commit_tick"] >= cancel_at:
                fail(
                    f"Transaction {tid!r} committed at tick {trec['commit_tick']} "
                    f"on/after cancel_at={cancel_at}",
                    "cancellation_violation",
                )
        if deadline is not None and trec["status"] == "committed":
            if trec["commit_tick"] is None or trec["commit_tick"] >= deadline:
                fail(
                    f"Transaction {tid!r} committed at tick {trec['commit_tick']} "
                    f"on/after deadline={deadline}",
                    "deadline_violation",
                )

    # Check stats consistency
    for st_name in ("committed", "aborted", "cancelled", "timed_out"):
        actual_cnt = sum(1 for r in result["transactions"].values() if r["status"] == st_name)
        if stats.get(st_name) != actual_cnt:
            fail(f"stats[{st_name!r}]={stats.get(st_name)} != actual {actual_cnt}", "schema_violation")

    # 5. Case-Specific Expectations
    for tid in expect.get("must_commit") or []:
        st = result["transactions"][tid]["status"]
        if st != "committed":
            fail(f"Expected tx {tid!r} to commit, got status={st!r}")

    for tid, exp_st in (expect.get("must_status") or {}).items():
        st = result["transactions"][tid]["status"]
        if st != exp_st:
            fail(f"Expected tx {tid!r} status={exp_st!r}, got {st!r}")

    for var, exp_val in (expect.get("expected_vars") or {}).items():
        if result["vars"].get(var) != exp_val:
            fail(f"Expected vars[{var!r}]={exp_val!r}, got {result['vars'].get(var)!r}")

    for var, exp_ver in (expect.get("expected_versions") or {}).items():
        if result["versions"].get(var) != exp_ver:
            fail(f"Expected versions[{var!r}]={exp_ver!r}, got {result['versions'].get(var)!r}")

    for inv in expect.get("invariants") or []:
        kind = inv["kind"]
        if kind == "sum_eq":
            s = sum(result["vars"][v] for v in inv["vars"])
            if s != inv["value"]:
                fail(f"Invariant sum({inv['vars']}) == {inv['value']} failed: got {s}")
        elif kind == "sum_ge":
            s = sum(result["vars"][v] for v in inv["vars"])
            if s < inv["value"]:
                fail(f"Invariant sum({inv['vars']}) >= {inv['value']} failed: got {s}")
        elif kind == "non_negative":
            for v in inv["vars"]:
                if result["vars"][v] < 0:
                    fail(f"Invariant {v} >= 0 failed: got {result['vars'][v]}")
        elif kind == "var_in":
            val = result["vars"][inv["var"]]
            if val not in inv["allowed"]:
                fail(f"Invariant {inv['var']} in {inv['allowed']!r} failed: got {val!r}")
        elif kind == "queue_conservation":
            in_qs = sum(len(result["vars"][q]) for q in inv["queues"])
            consumed = len(result["vars"][inv["consumed"]])
            produced = result["vars"][inv["produced"]]
            if in_qs + consumed != produced:
                fail(
                    f"Queue conservation failed: in_queues({in_qs}) + consumed({consumed}) != produced({produced})"
                )
        else:
            fail(f"Unknown oracle invariant kind: {kind!r}")

    if "expected_events" in expect:
        actual_ev_pairs = [(e["tx_id"], e["event"]) for e in events]
        exp_ev_pairs = [tuple(x) for x in expect["expected_events"]]
        if actual_ev_pairs != exp_ev_pairs:
            fail(f"Expected events {exp_ev_pairs!r}, got {actual_ev_pairs!r}")

    if "expected_event_multiset" in expect:
        actual_mc = Counter((e["tx_id"], e["event"]) for e in events)
        exp_mc = Counter(tuple(x) for x in expect["expected_event_multiset"])
        if actual_mc != exp_mc:
            fail(f"Expected event multiset {dict(exp_mc)!r}, got {dict(actual_mc)!r}")

    for bad_ev in expect.get("forbidden_events") or []:
        if any(e["event"] == bad_ev for e in events):
            fail(f"Forbidden event {bad_ev!r} leaked into global events", "side_effect_leak")

    for before_id, after_id in expect.get("commit_order") or []:
        b_seq = result["transactions"][before_id]["commit_seq"]
        a_seq = result["transactions"][after_id]["commit_seq"]
        if b_seq is None or a_seq is None or not (b_seq < a_seq):
            fail(f"Expected commit order {before_id} ({b_seq}) < {after_id} ({a_seq})")

    for tid, max_r in (expect.get("max_conflict_retries") or {}).items():
        actual_r = result["transactions"][tid]["conflict_retries"]
        if actual_r > max_r:
            fail(f"Expected {tid!r} conflict_retries <= {max_r}, got {actual_r}")

    for tid, min_r in (expect.get("min_conflict_retries") or {}).items():
        actual_r = result["transactions"][tid]["conflict_retries"]
        if actual_r < min_r:
            fail(f"Expected {tid!r} conflict_retries >= {min_r}, got {actual_r}")

    for tid, min_p in (expect.get("min_parks") or {}).items():
        actual_p = result["transactions"][tid]["parks"]
        if actual_p < min_p:
            fail(f"Expected {tid!r} parks >= {min_p}, got {actual_p}")

    for tid, min_s in (expect.get("min_stale_retries") or {}).items():
        actual_s = result["transactions"][tid]["stale_retries"]
        if actual_s < min_s:
            fail(f"Expected {tid!r} stale_retries >= {min_s}, got {actual_s}")

    for tid, exact_a in (expect.get("exact_attempts") or {}).items():
        actual_a = result["transactions"][tid]["attempts"]
        if actual_a != exact_a:
            fail(f"Expected {tid!r} attempts == {exact_a}, got {actual_a}")

    for tid, max_a in (expect.get("max_attempts") or {}).items():
        actual_a = result["transactions"][tid]["attempts"]
        if actual_a > max_a:
            fail(f"Expected {tid!r} attempts <= {max_a}, got {actual_a}")

    for tid, req_keys in (expect.get("required_read_set_keys") or {}).items():
        actual_keys = set((result["transactions"][tid].get("read_set") or {}).keys())
        missing_k = set(req_keys) - actual_keys
        if missing_k:
            fail(
                f"Expected {tid!r} committed read_set to contain {sorted(req_keys)}, "
                f"missing {sorted(missing_k)} (actual={sorted(actual_keys)})"
            )

    if expect.get("empty_watchlists"):
        non_empty = {k: v for k, v in result["watchlists"].items() if v}
        if non_empty:
            fail(f"Expected all watchlists empty, found {non_empty!r}")

    if "expected_watchlists" in expect:
        for var, exp_list in expect["expected_watchlists"].items():
            actual_set = set(result["watchlists"].get(var) or [])
            if actual_set != set(exp_list):
                fail(f"Expected watchlists[{var!r}]={sorted(exp_list)!r}, got {sorted(actual_set)!r}")

    if "max_ticks" in expect:
        if stats["ticks"] > expect["max_ticks"]:
            fail(f"Expected ticks <= {expect['max_ticks']}, got {stats['ticks']}")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "blockers": blockers,
    }
