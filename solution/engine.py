from __future__ import annotations

import copy
import json
import operator
import sys
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union


class EvalError(Exception):
    """Raised when an instruction expression or TVar reference is malformed."""


_BINARY_OPS: Dict[str, Callable[[Any, Any], Any]] = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "//": operator.floordiv,
    "%": operator.mod,
}


def eval_expr(expr: Any, env: Dict[str, Any]) -> Any:
    """Evaluate a pure JSON expression against transaction-local registers."""
    if isinstance(expr, str):
        if expr.startswith("$"):
            reg = expr[1:]
            if reg not in env:
                raise EvalError(f"Undefined local register: ${reg}")
            return copy.deepcopy(env[reg])
        return expr
    if isinstance(expr, (int, float, bool)) or expr is None:
        return expr
    if isinstance(expr, dict):
        return {k: eval_expr(v, env) for k, v in expr.items()}
    if isinstance(expr, list):
        if not expr:
            return []
        op, args = expr[0], expr[1:]
        if op == "lit":
            return copy.deepcopy(args[0]) if args else None
        if op == "list":
            return [eval_expr(a, env) for a in args]
        if op == "and":
            return all(eval_expr(a, env) for a in args)
        if op == "or":
            return any(eval_expr(a, env) for a in args)
        if op == "not":
            return not bool(eval_expr(args[0], env))

        vals = [eval_expr(a, env) for a in args]
        if op in _BINARY_OPS:
            return _BINARY_OPS[op](vals[0], vals[1])
        if op == "+":
            res = vals[0]
            for v in vals[1:]:
                res = res + v
            return res
        if op == "-":
            if len(vals) == 1:
                return -vals[0]
            res = vals[0]
            for v in vals[1:]:
                res = res - v
            return res
        if op == "*":
            res = vals[0]
            for v in vals[1:]:
                res = res * v
            return res
        if op == "min":
            return min(vals)
        if op == "max":
            return max(vals)
        if op == "abs":
            return abs(vals[0])
        if op == "len":
            return len(vals[0])
        if op == "concat":
            res = copy.deepcopy(vals[0])
            for v in vals[1:]:
                res = res + copy.deepcopy(v)
            return res
        if op == "head":
            return copy.deepcopy(vals[0][0])
        if op == "tail":
            return copy.deepcopy(vals[0][1:])
        if op == "append":
            return list(copy.deepcopy(vals[0])) + [copy.deepcopy(vals[1])]
        raise EvalError(f"Unknown expression operator: {op!r}")
    raise EvalError(f"Unsupported expression type: {type(expr).__name__}")


@dataclass
class TVar:
    name: str
    value: Any
    version: int = 0
    watchers: List[str] = field(default_factory=list)


@dataclass
class Frame:
    ops: List[Dict[str, Any]]
    idx: int = 0

    def done(self) -> bool:
        return self.idx >= len(self.ops)


@dataclass
class OrElseFrame:
    phase: str  # "first" | "second"
    second_ops: List[Dict[str, Any]]
    checkpoint: Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]


StackItem = Union[Frame, OrElseFrame]


@dataclass
class TxState:
    tx_id: str
    ops: List[Dict[str, Any]]
    submit_at: int = 0
    cancel_at: Optional[int] = None
    deadline: Optional[int] = None
    priority: int = 0

    status: str = "pending"
    attempts: int = 0
    conflict_retries: int = 0
    parks: int = 0
    stale_retries: int = 0
    commit_seq: Optional[int] = None
    commit_tick: Optional[int] = None
    terminal_tick: Optional[int] = None
    abort_reason: Optional[str] = None

    active: bool = False
    stack: List[StackItem] = field(default_factory=list)
    locals: Dict[str, Any] = field(default_factory=dict)
    read_set: Dict[str, int] = field(default_factory=dict)
    write_set: Dict[str, Any] = field(default_factory=dict)
    emit_buf: List[Dict[str, Any]] = field(default_factory=list)
    watched_vars: Set[str] = field(default_factory=set)

    committed_read_set: Dict[str, int] = field(default_factory=dict)
    committed_write_set: Dict[str, Any] = field(default_factory=dict)
    observations: List[Dict[str, Any]] = field(default_factory=list)


TERMINAL_STATUSES = {"committed", "aborted", "cancelled", "timed_out"}


class STMRuntime:
    """Deterministic Serializable Optimistic STM Runtime.

    Guarantees:
      - Strict Opacity & Read/Write-Set Atomicity (buffered writes + RYOW,
        read-set version validation on every global read and at commit).
      - Zero-Side-Effect Rollback (writes and `emit` events buffered per attempt
        and flushed strictly on atomic commit; full rollback on conflict, abort,
        assert failure, or cancellation).
      - Anti-Starvation Contention Management (deterministic escalation to
        exclusive reservation once `conflict_retries >= starvation_threshold`,
        always released immediately on commit, abort, `retry` park, cancel, or
        deadline).
      - Blocking `retry()` with stale read-set pre-park validation (preventing
        lost wakeups) and arbitrarily nested `or_else(first, second)` with
        checkpoint rollback of `first` and union read-set preservation.
      - Cancellation & deadline waiter cleanup across all TVar watchlists with
        zero dangling subscriptions and zero ghost wakeups.
    """

    def __init__(self, workload: Dict[str, Any]) -> None:
        cfg = workload.get("config") or {}
        self.max_ticks: int = int(cfg.get("max_ticks", 500))
        self.quantum: int = max(1, int(cfg.get("quantum", 1)))
        self.starvation_threshold: int = max(1, int(cfg.get("starvation_threshold", 3)))

        self.tvars: Dict[str, TVar] = {
            name: TVar(name=name, value=copy.deepcopy(val), version=0)
            for name, val in (workload.get("vars") or {}).items()
        }
        self.txs: Dict[str, TxState] = {}
        self.tx_order: List[str] = []
        for raw in workload.get("transactions") or []:
            tx = TxState(
                tx_id=str(raw["id"]),
                ops=copy.deepcopy(raw.get("ops") or []),
                submit_at=int(raw.get("submit_at", 0)),
                cancel_at=None if raw.get("cancel_at") is None else int(raw["cancel_at"]),
                deadline=None if raw.get("deadline") is None else int(raw["deadline"]),
                priority=int(raw.get("priority", 0)),
            )
            self.txs[tx.tx_id] = tx
            self.tx_order.append(tx.tx_id)

        self.ready_queue: deque[str] = deque()
        self.reserved_tx_id: Optional[str] = None
        self.events: List[Dict[str, Any]] = []
        self.commits: List[Dict[str, Any]] = []
        self.commit_seq: int = 0
        self.ghost_wakeups: int = 0
        self.ticks_executed: int = 0

    def _reset_attempt_buffers(self, tx: TxState) -> None:
        tx.active = False
        tx.stack.clear()
        tx.locals.clear()
        tx.read_set.clear()
        tx.write_set.clear()
        tx.emit_buf.clear()

    def _start_attempt(self, tx: TxState) -> None:
        self._reset_attempt_buffers(tx)
        tx.active = True
        tx.attempts += 1
        tx.status = "running"
        tx.stack = [Frame(ops=tx.ops, idx=0)]
        self._trim_stack(tx)

    def _trim_stack(self, tx: TxState) -> None:
        while tx.stack:
            top = tx.stack[-1]
            if isinstance(top, Frame):
                if top.done():
                    tx.stack.pop()
                else:
                    break
            else:
                # An OrElseFrame exposed on top means its active branch
                # completed normally without hitting `retry`, so finish it.
                tx.stack.pop()

    def _validate_read_set(self, tx: TxState) -> bool:
        for var, ver in tx.read_set.items():
            if self.tvars[var].version != ver:
                return False
        return True

    def _unsubscribe_all(self, tx: TxState) -> None:
        for var in list(tx.watched_vars):
            watchers = self.tvars[var].watchers
            if tx.tx_id in watchers:
                watchers.remove(tx.tx_id)
        tx.watched_vars.clear()

    def _remove_from_ready_queue(self, tx_id: str) -> None:
        if tx_id in self.ready_queue:
            self.ready_queue = deque(x for x in self.ready_queue if x != tx_id)

    def _release_reservation(self, tx_id: str) -> None:
        if self.reserved_tx_id == tx_id:
            self.reserved_tx_id = None

    def _enqueue_ready(self, tx: TxState) -> None:
        tx.status = "ready"
        if tx.tx_id not in self.ready_queue:
            self.ready_queue.append(tx.tx_id)

    def _conflict_abort(self, tx: TxState) -> None:
        self._reset_attempt_buffers(tx)
        self._release_reservation(tx.tx_id)
        tx.conflict_retries += 1
        self._enqueue_ready(tx)

    def _terminate_tx(
        self,
        tx: TxState,
        status: str,
        tick: int,
        abort_reason: Optional[str] = None,
    ) -> None:
        self._reset_attempt_buffers(tx)
        self._unsubscribe_all(tx)
        self._remove_from_ready_queue(tx.tx_id)
        self._release_reservation(tx.tx_id)
        tx.status = status
        tx.terminal_tick = tick
        if abort_reason is not None:
            tx.abort_reason = abort_reason

    def _commit_tx(self, tx: TxState, tick: int) -> bool:
        if not self._validate_read_set(tx):
            self._conflict_abort(tx)
            return False

        self.commit_seq += 1
        written_vars = sorted(tx.write_set.keys())
        new_versions: Dict[str, int] = {}
        for var in written_vars:
            self.tvars[var].value = copy.deepcopy(tx.write_set[var])
            self.tvars[var].version += 1
            new_versions[var] = self.tvars[var].version

        for ev in tx.emit_buf:
            self.events.append({
                "tx_id": tx.tx_id,
                "event": ev["event"],
                "data": copy.deepcopy(ev["data"]),
                "commit_seq": self.commit_seq,
                "tick": tick,
            })

        self.commits.append({
            "commit_seq": self.commit_seq,
            "tx_id": tx.tx_id,
            "tick": tick,
            "reads": dict(tx.read_set),
            "writes": copy.deepcopy(tx.write_set),
            "new_versions": new_versions,
        })

        tx.committed_read_set = dict(tx.read_set)
        tx.committed_write_set = copy.deepcopy(tx.write_set)
        tx.commit_seq = self.commit_seq
        tx.commit_tick = tick
        self._terminate_tx(tx, "committed", tick)

        if written_vars:
            self._wake_waiters(written_vars)
        return True

    def _wake_waiters(self, written_vars: List[str]) -> None:
        to_wake: List[str] = []
        seen: Set[str] = set()
        for var in written_vars:
            for wid in list(self.tvars[var].watchers):
                if wid not in seen:
                    seen.add(wid)
                    to_wake.append(wid)

        for wid in to_wake:
            wtx = self.txs[wid]
            if wtx.status in TERMINAL_STATUSES:
                self.ghost_wakeups += 1
                self._unsubscribe_all(wtx)
                continue
            self._unsubscribe_all(wtx)
            self._enqueue_ready(wtx)

    def _handle_retry(self, tx: TxState) -> bool:
        """Process a `retry` op. Returns True if handled inside an `or_else`,
        False if the attempt ended (stale-retry or parked)."""
        while tx.stack:
            top = tx.stack[-1]
            if isinstance(top, OrElseFrame) and top.phase == "first":
                saved_writes, saved_emits, saved_locals = top.checkpoint
                tx.write_set = copy.deepcopy(saved_writes)
                tx.emit_buf = copy.deepcopy(saved_emits)
                tx.locals = copy.deepcopy(saved_locals)
                # Intentionally retain tx.read_set so union read-set covers
                # both `first` and `second` for commit validation & waitlists.
                top.phase = "second"
                if top.second_ops:
                    tx.stack.append(Frame(ops=top.second_ops, idx=0))
                self._trim_stack(tx)
                return True
            tx.stack.pop()

        # Top-level `retry`: validate read-set BEFORE parking to avoid lost wakeup.
        if not self._validate_read_set(tx):
            self._reset_attempt_buffers(tx)
            self._release_reservation(tx.tx_id)
            tx.stale_retries += 1
            self._enqueue_ready(tx)
            return False

        watch_vars = sorted(tx.read_set.keys())
        self._reset_attempt_buffers(tx)
        self._release_reservation(tx.tx_id)
        tx.status = "waiting"
        tx.parks += 1
        for var in watch_vars:
            if tx.tx_id not in self.tvars[var].watchers:
                self.tvars[var].watchers.append(tx.tx_id)
            tx.watched_vars.add(var)
        return False

    def _has_future_activity(self, next_tick: int) -> bool:
        if self.reserved_tx_id is not None or self.ready_queue:
            return True
        for tx in self.txs.values():
            if tx.status == "pending" and tx.submit_at >= next_tick:
                return True
            if tx.status not in TERMINAL_STATUSES:
                if (tx.cancel_at is not None and tx.cancel_at >= next_tick) or (
                    tx.deadline is not None and tx.deadline >= next_tick
                ):
                    return True
        return False

    def _select_next_tx(self) -> Optional[str]:
        if self.reserved_tx_id is not None:
            rtx = self.txs[self.reserved_tx_id]
            if rtx.status in ("ready", "running"):
                self._remove_from_ready_queue(self.reserved_tx_id)
                return self.reserved_tx_id
            self.reserved_tx_id = None

        if not self.ready_queue:
            return None

        # Anti-starvation escalation: grant exclusive contention reservation to
        # the highest-priority oldest ready transaction reaching threshold.
        escalated = [
            self.txs[tid]
            for tid in self.ready_queue
            if self.txs[tid].conflict_retries >= self.starvation_threshold
        ]
        if escalated:
            escalated.sort(key=lambda t: (-t.priority, t.submit_at, t.tx_id))
            chosen = escalated[0]
            self._remove_from_ready_queue(chosen.tx_id)
            self.reserved_tx_id = chosen.tx_id
            return chosen.tx_id

        return self.ready_queue.popleft()

    def _step_tx(self, tx: TxState, tick: int) -> None:
        if not tx.active:
            self._start_attempt(tx)
        else:
            tx.status = "running"

        for _ in range(self.quantum):
            self._trim_stack(tx)
            if not tx.stack:
                self._commit_tx(tx, tick)
                return

            frame = tx.stack[-1]
            assert isinstance(frame, Frame)
            instr = frame.ops[frame.idx]
            frame.idx += 1
            op = instr["op"]

            if op == "noop":
                pass
            elif op == "set":
                tx.locals[instr["into"]] = eval_expr(instr["val"], tx.locals)
            elif op == "read":
                var = instr["var"]
                if var not in self.tvars:
                    raise EvalError(f"Unknown TVar: {var!r}")
                if var in tx.write_set:
                    val = copy.deepcopy(tx.write_set[var])
                    tx.observations.append({
                        "attempt": tx.attempts, "var": var,
                        "value": copy.deepcopy(val), "version": None,
                        "source": "write_set", "tick": tick,
                    })
                    tx.locals[instr["into"]] = val
                else:
                    # Strict Opacity: validate all prior reads before exposing a new TVar.
                    if not self._validate_read_set(tx):
                        self._conflict_abort(tx)
                        return
                    tvar = self.tvars[var]
                    val = copy.deepcopy(tvar.value)
                    tx.read_set[var] = tvar.version
                    tx.observations.append({
                        "attempt": tx.attempts, "var": var,
                        "value": copy.deepcopy(val), "version": tvar.version,
                        "source": "tvar", "tick": tick,
                    })
                    tx.locals[instr["into"]] = val
            elif op == "write":
                var = instr["var"]
                if var not in self.tvars:
                    raise EvalError(f"Unknown TVar: {var!r}")
                val = eval_expr(instr["val"], tx.locals)
                tx.write_set[var] = copy.deepcopy(val)
            elif op == "emit":
                data = eval_expr(instr.get("data", {}), tx.locals)
                tx.emit_buf.append({
                    "event": instr["event"],
                    "data": copy.deepcopy(data),
                })
            elif op == "assert":
                if not eval_expr(instr["cond"], tx.locals):
                    reason = str(instr.get("msg", "assertion failed"))
                    self._terminate_tx(tx, "aborted", tick, abort_reason=reason)
                    return
            elif op == "abort":
                reason = str(instr.get("reason", "aborted"))
                self._terminate_tx(tx, "aborted", tick, abort_reason=reason)
                return
            elif op == "if":
                branch = (
                    instr.get("then", [])
                    if eval_expr(instr["cond"], tx.locals)
                    else instr.get("else", [])
                )
                if branch:
                    tx.stack.append(Frame(ops=branch, idx=0))
            elif op == "or_else":
                checkpoint = (
                    copy.deepcopy(tx.write_set),
                    copy.deepcopy(tx.emit_buf),
                    copy.deepcopy(tx.locals),
                )
                tx.stack.append(
                    OrElseFrame(
                        phase="first",
                        second_ops=instr.get("second", []),
                        checkpoint=checkpoint,
                    )
                )
                first_ops = instr.get("first", [])
                if first_ops:
                    tx.stack.append(Frame(ops=first_ops, idx=0))
            elif op == "retry":
                if not self._handle_retry(tx):
                    return
            else:
                raise EvalError(f"Unknown op: {op!r}")

            self._trim_stack(tx)

        if tx.status == "running" and self.reserved_tx_id != tx.tx_id:
            self._enqueue_ready(tx)

    def _process_tick_events(self, tick: int) -> None:
        # 1. Submissions arriving at this tick
        arrivals = [
            tx for tx in self.txs.values()
            if tx.status == "pending" and tx.submit_at == tick
        ]
        arrivals.sort(key=lambda t: (-t.priority, t.tx_id))
        for tx in arrivals:
            self._enqueue_ready(tx)

        # 2. Cancellations taking effect at or before this tick
        for tx_id in sorted(self.txs.keys()):
            tx = self.txs[tx_id]
            if (
                tx.status not in TERMINAL_STATUSES
                and tx.cancel_at is not None
                and tick >= tx.cancel_at
            ):
                self._terminate_tx(tx, "cancelled", tick)

        # 3. Deadlines expiring at or before this tick
        for tx_id in sorted(self.txs.keys()):
            tx = self.txs[tx_id]
            if (
                tx.status not in TERMINAL_STATUSES
                and tx.deadline is not None
                and tick >= tx.deadline
            ):
                self._terminate_tx(tx, "timed_out", tick)

    def run(self) -> Dict[str, Any]:
        for tick in range(self.max_ticks):
            self._process_tick_events(tick)

            tx_id = self._select_next_tx()
            if tx_id is None:
                self.ticks_executed = tick + 1
                if not self._has_future_activity(tick + 1):
                    break
                continue

            self._step_tx(self.txs[tx_id], tick)
            self.ticks_executed = tick + 1
            if not self._has_future_activity(tick + 1):
                break

        return self._build_result()

    def _build_result(self) -> Dict[str, Any]:
        watchlists = {name: list(tvar.watchers) for name, tvar in sorted(self.tvars.items())}
        dangling = [
            {"var": var, "tx_id": wid}
            for var, waiters in watchlists.items()
            for wid in waiters
            if self.txs[wid].status in TERMINAL_STATUSES
        ]
        tx_out: Dict[str, Dict[str, Any]] = {}
        counts = {"committed": 0, "aborted": 0, "cancelled": 0, "timed_out": 0}
        for tx_id in self.tx_order:
            tx = self.txs[tx_id]
            final_status = "incomplete" if tx.status in ("pending", "ready", "running") else tx.status
            if final_status in counts:
                counts[final_status] += 1
            tx_out[tx_id] = {
                "status": final_status,
                "attempts": tx.attempts,
                "conflict_retries": tx.conflict_retries,
                "parks": tx.parks,
                "stale_retries": tx.stale_retries,
                "commit_seq": tx.commit_seq,
                "commit_tick": tx.commit_tick,
                "terminal_tick": tx.terminal_tick,
                "abort_reason": tx.abort_reason,
                "read_set": dict(tx.committed_read_set),
                "write_set": copy.deepcopy(tx.committed_write_set),
                "observations": copy.deepcopy(tx.observations),
            }
        return {
            "vars": {name: copy.deepcopy(tvar.value) for name, tvar in sorted(self.tvars.items())},
            "versions": {name: tvar.version for name, tvar in sorted(self.tvars.items())},
            "events": copy.deepcopy(self.events),
            "transactions": tx_out,
            "commits": copy.deepcopy(self.commits),
            "watchlists": watchlists,
            "stats": {
                "ticks": self.ticks_executed,
                **counts,
                "total_conflict_retries": sum(t.conflict_retries for t in self.txs.values()),
                "total_parks": sum(t.parks for t in self.txs.values()),
                "total_stale_retries": sum(t.stale_retries for t in self.txs.values()),
                "ghost_wakeups": self.ghost_wakeups,
                "active_watchers_at_end": sum(len(w) for w in watchlists.values()),
                "dangling_watchers": dangling,
            },
        }


def run(workload: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a deterministic STM workload and return the structured trace."""
    return STMRuntime(workload).run()


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        sys.stderr.write("Usage: python3 engine.py <workload.json>\n")
        return 2
    with open(args[0], "r", encoding="utf-8") as fh:
        workload = json.load(fh)
    sys.stdout.write(json.dumps(run(workload), indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
