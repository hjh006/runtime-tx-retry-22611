from __future__ import annotations

import copy
import json
import operator
import sys
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set


class EvalError(Exception):
    """Raised when an instruction expression is malformed."""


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
class Checkpoint:
    write_set: Dict[str, Any]
    emit_buf: List[Dict[str, Any]]
    locals: Dict[str, Any]


@dataclass
class Frame:
    ops: List[Dict[str, Any]]
    idx: int = 0
    is_or_else_first: bool = False
    second_ops: Optional[List[Dict[str, Any]]] = None
    checkpoint: Optional[Checkpoint] = None

    def done(self) -> bool:
        return self.idx >= len(self.ops)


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
    stack: List[Frame] = field(default_factory=list)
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
    """Deterministic optimistic STM runtime enforcing strict serializability and opacity."""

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

    def _clear_attempt_state(self, tx: TxState) -> None:
        tx.locals = {}
        tx.read_set = {}
        tx.write_set = {}
        tx.emit_buf = []
        tx.stack = []

    def _start_attempt(self, tx: TxState) -> None:
        tx.active = True
        tx.attempts += 1
        tx.status = "running"
        tx.locals = {}
        tx.read_set = {}
        tx.write_set = {}
        tx.emit_buf = []
        tx.stack = [Frame(ops=tx.ops, idx=0)]
        self._trim_stack(tx)

    def _trim_stack(self, tx: TxState) -> None:
        while tx.stack and tx.stack[-1].done():
            tx.stack.pop()

    def _validate_read_set(self, tx: TxState) -> bool:
        return all(self.tvars[var].version == ver for var, ver in tx.read_set.items())

    def _unsubscribe_all(self, tx: TxState) -> None:
        for var in list(tx.watched_vars):
            watchers = self.tvars[var].watchers
            if tx.tx_id in watchers:
                watchers.remove(tx.tx_id)
        tx.watched_vars.clear()

    def _remove_from_ready(self, tx_id: str) -> None:
        if tx_id in self.ready_queue:
            self.ready_queue = deque(wid for wid in self.ready_queue if wid != tx_id)

    def _release_reservation(self, tx_id: str) -> None:
        if self.reserved_tx_id == tx_id:
            self.reserved_tx_id = None

    def _requeue_after_retry(self, tx: TxState) -> None:
        self._clear_attempt_state(tx)
        tx.active = False
        tx.status = "ready"
        if self.reserved_tx_id != tx.tx_id:
            self.ready_queue.append(tx.tx_id)

    def _terminate_tx(
        self,
        tx: TxState,
        status: str,
        tick: int,
        abort_reason: Optional[str] = None,
    ) -> None:
        self._clear_attempt_state(tx)
        self._unsubscribe_all(tx)
        self._remove_from_ready(tx.tx_id)
        self._release_reservation(tx.tx_id)
        tx.active = False
        tx.status = status
        tx.terminal_tick = tick
        if abort_reason is not None:
            tx.abort_reason = abort_reason

    def _wake_watchers(self, written_vars: List[str]) -> None:
        to_wake: Set[str] = set()
        for var in written_vars:
            for wid in list(self.tvars[var].watchers):
                to_wake.add(wid)
        if not to_wake:
            return
        ordered = sorted(to_wake, key=lambda wid: (-self.txs[wid].priority, wid))
        for wid in ordered:
            wtx = self.txs[wid]
            self._unsubscribe_all(wtx)
            if wtx.status != "waiting":
                self.ghost_wakeups += 1
                continue
            wtx.status = "ready"
            if wid not in self.ready_queue and self.reserved_tx_id != wid:
                self.ready_queue.append(wid)

    def _commit_tx(self, tx: TxState, tick: int) -> bool:
        if not self._validate_read_set(tx):
            tx.conflict_retries += 1
            self._requeue_after_retry(tx)
            return False

        self.commit_seq += 1
        written_vars = sorted(tx.write_set.keys())
        new_versions: Dict[str, int] = {}
        for var in written_vars:
            self.tvars[var].value = copy.deepcopy(tx.write_set[var])
            self.tvars[var].version += 1
            new_versions[var] = self.tvars[var].version

        self.commits.append({
            "commit_seq": self.commit_seq,
            "tx_id": tx.tx_id,
            "tick": tick,
            "reads": dict(tx.read_set),
            "writes": copy.deepcopy(tx.write_set),
            "new_versions": new_versions,
        })
        for ev in tx.emit_buf:
            self.events.append({
                "tx_id": ev["tx_id"],
                "event": ev["event"],
                "data": copy.deepcopy(ev["data"]),
                "commit_seq": self.commit_seq,
                "tick": tick,
            })

        tx.committed_read_set = dict(tx.read_set)
        tx.committed_write_set = copy.deepcopy(tx.write_set)
        tx.status = "committed"
        tx.active = False
        tx.commit_seq = self.commit_seq
        tx.commit_tick = tick
        tx.terminal_tick = tick
        self._clear_attempt_state(tx)
        self._release_reservation(tx.tx_id)
        if written_vars:
            self._wake_watchers(written_vars)
        return True

    def _handle_retry(self, tx: TxState) -> bool:
        while tx.stack:
            popped = tx.stack.pop()
            if popped.is_or_else_first:
                cp = popped.checkpoint
                assert cp is not None
                tx.write_set = copy.deepcopy(cp.write_set)
                tx.emit_buf = copy.deepcopy(cp.emit_buf)
                tx.locals = copy.deepcopy(cp.locals)
                if popped.second_ops:
                    tx.stack.append(Frame(ops=popped.second_ops, idx=0))
                return True

        # Top-level retry: validate read-set first to prevent lost wakeups.
        if not self._validate_read_set(tx):
            tx.stale_retries += 1
            self._requeue_after_retry(tx)
            return False

        watch_vars = sorted(tx.read_set.keys())
        self._clear_attempt_state(tx)
        self._release_reservation(tx.tx_id)
        tx.active = False
        tx.status = "waiting"
        tx.parks += 1
        for var in watch_vars:
            if tx.tx_id not in self.tvars[var].watchers:
                self.tvars[var].watchers.append(tx.tx_id)
            tx.watched_vars.add(var)
        return False

    def _has_future_activity(self, tick: int) -> bool:
        if self.reserved_tx_id is not None or self.ready_queue:
            return True
        for tx in self.txs.values():
            if tx.status == "pending" and tx.submit_at >= tick:
                return True
            if tx.status not in TERMINAL_STATUSES:
                if (tx.cancel_at is not None and tx.cancel_at >= tick) or (
                    tx.deadline is not None and tx.deadline >= tick
                ):
                    return True
        return False

    def _select_next_tx(self) -> Optional[TxState]:
        if self.reserved_tx_id is not None:
            return self.txs[self.reserved_tx_id]
        if not self.ready_queue:
            return None
        starved = [
            self.txs[tx_id]
            for tx_id in self.ready_queue
            if self.txs[tx_id].conflict_retries >= self.starvation_threshold
        ]
        if starved:
            chosen = min(starved, key=lambda t: (-t.priority, t.submit_at, t.tx_id))
            self._remove_from_ready(chosen.tx_id)
            self.reserved_tx_id = chosen.tx_id
            return chosen
        return self.txs[self.ready_queue.popleft()]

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
            instr = frame.ops[frame.idx]
            frame.idx += 1
            op = instr["op"]

            if op == "noop":
                pass
            elif op == "set":
                tx.locals[instr["into"]] = eval_expr(instr["val"], tx.locals)
            elif op == "read":
                var = instr["var"]
                if var in tx.write_set:
                    val = copy.deepcopy(tx.write_set[var])
                    tx.observations.append({
                        "attempt": tx.attempts,
                        "var": var,
                        "value": copy.deepcopy(val),
                        "version": None,
                        "source": "write_set",
                        "tick": tick,
                    })
                else:
                    if not self._validate_read_set(tx):
                        tx.conflict_retries += 1
                        self._requeue_after_retry(tx)
                        return
                    tvar = self.tvars[var]
                    val = copy.deepcopy(tvar.value)
                    tx.read_set[var] = tvar.version
                    tx.observations.append({
                        "attempt": tx.attempts,
                        "var": var,
                        "value": copy.deepcopy(val),
                        "version": tvar.version,
                        "source": "tvar",
                        "tick": tick,
                    })
                tx.locals[instr["into"]] = val
            elif op == "write":
                var = instr["var"]
                val = eval_expr(instr["val"], tx.locals)
                tx.write_set[var] = copy.deepcopy(val)
            elif op == "emit":
                data = eval_expr(instr.get("data", {}), tx.locals)
                tx.emit_buf.append({
                    "tx_id": tx.tx_id,
                    "event": instr["event"],
                    "data": copy.deepcopy(data),
                    "commit_seq": 0,
                    "tick": tick,
                })
            elif op == "assert":
                if not eval_expr(instr["cond"], tx.locals):
                    self._terminate_tx(
                        tx,
                        "aborted",
                        tick,
                        abort_reason=str(instr.get("msg", "assertion failed")),
                    )
                    return
            elif op == "abort":
                self._terminate_tx(
                    tx,
                    "aborted",
                    tick,
                    abort_reason=str(instr.get("reason", "aborted")),
                )
                return
            elif op == "if":
                branch = instr.get("then", []) if eval_expr(instr["cond"], tx.locals) else instr.get("else", [])
                if branch:
                    tx.stack.append(Frame(ops=branch, idx=0))
            elif op == "or_else":
                first_ops = instr.get("first") or []
                second_ops = instr.get("second") or []
                if first_ops:
                    cp = Checkpoint(
                        write_set=copy.deepcopy(tx.write_set),
                        emit_buf=copy.deepcopy(tx.emit_buf),
                        locals=copy.deepcopy(tx.locals),
                    )
                    tx.stack.append(
                        Frame(
                            ops=first_ops,
                            idx=0,
                            is_or_else_first=True,
                            second_ops=second_ops,
                            checkpoint=cp,
                        )
                    )
            elif op == "retry":
                if not self._handle_retry(tx):
                    return
            else:
                raise EvalError(f"Unknown op: {op!r}")

            self._trim_stack(tx)

        if tx.status == "running" and self.reserved_tx_id != tx.tx_id:
            tx.status = "ready"
            self.ready_queue.append(tx.tx_id)

    def run(self) -> Dict[str, Any]:
        for tick in range(self.max_ticks):
            # 1. Submissions
            arrivals = [tx for tx in self.txs.values() if tx.status == "pending" and tx.submit_at == tick]
            arrivals.sort(key=lambda t: (-t.priority, t.tx_id))
            for tx in arrivals:
                tx.status = "ready"
                self.ready_queue.append(tx.tx_id)

            # 2. Cancellations
            for tx_id in self.tx_order:
                tx = self.txs[tx_id]
                if tx.status not in TERMINAL_STATUSES and tx.cancel_at is not None and tick >= tx.cancel_at:
                    self._terminate_tx(tx, "cancelled", tick)

            # 3. Deadlines
            for tx_id in self.tx_order:
                tx = self.txs[tx_id]
                if tx.status not in TERMINAL_STATUSES and tx.deadline is not None and tick >= tx.deadline:
                    self._terminate_tx(tx, "timed_out", tick)

            # 4. Selection & 5. Step
            selected = self._select_next_tx()
            if selected is not None:
                self._step_tx(selected, tick)

            # 6. Quiescence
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
                "status": final_status, "attempts": tx.attempts,
                "conflict_retries": tx.conflict_retries, "parks": tx.parks,
                "stale_retries": tx.stale_retries, "commit_seq": tx.commit_seq,
                "commit_tick": tx.commit_tick, "terminal_tick": tx.terminal_tick,
                "abort_reason": tx.abort_reason, "read_set": dict(tx.committed_read_set),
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
