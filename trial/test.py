from __future__ import annotations

import copy
import json
import random
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine  # noqa: E402


def assert_invariants_and_opacity(
    tc: unittest.TestCase,
    workload: Dict[str, Any],
    result: Dict[str, Any],
) -> List[Tuple[Dict[str, Any], Dict[str, int], int]]:
    """Verify structural invariants, watchlist hygiene, strict opacity, and commit validity.

    Returns the list of snapshots (vars, versions, commit_tick) indexed by commit_seq.
    commit_seq=0 is the initial state before any commit.
    """
    init_vars = copy.deepcopy(workload.get("vars") or {})
    init_versions = {k: 0 for k in init_vars}
    snapshots: List[Tuple[Dict[str, Any], Dict[str, int], int]] = [
        (init_vars, init_versions, -1)
    ]

    commits = result["commits"]
    txs = result["transactions"]
    stats = result["stats"]

    # 1. Verify commit sequence linearity, read-set validity, and atomic version bumps.
    seen_committed_txs = set()
    for expected_seq, commit in enumerate(commits, start=1):
        tc.assertEqual(commit["commit_seq"], expected_seq)
        tx_id = commit["tx_id"]
        tc.assertNotIn(tx_id, seen_committed_txs)
        seen_committed_txs.add(tx_id)
        tc.assertEqual(txs[tx_id]["status"], "committed")
        tc.assertEqual(txs[tx_id]["commit_seq"], expected_seq)
        tc.assertEqual(txs[tx_id]["commit_tick"], commit["tick"])
        tc.assertEqual(txs[tx_id]["terminal_tick"], commit["tick"])

        prev_vars, prev_vers, prev_tick = snapshots[-1]
        tc.assertGreaterEqual(commit["tick"], prev_tick)
        for var, ver in commit["reads"].items():
            tc.assertEqual(prev_vers[var], ver, f"stale read in commit {commit}")

        next_vars = copy.deepcopy(prev_vars)
        next_vers = dict(prev_vers)
        expected_new_vers: Dict[str, int] = {}
        for var, val in commit["writes"].items():
            next_vars[var] = copy.deepcopy(val)
            next_vers[var] += 1
            expected_new_vers[var] = next_vers[var]
        tc.assertEqual(commit["new_versions"], expected_new_vers)
        snapshots.append((next_vars, next_vers, commit["tick"]))

    # Final vars and versions must match final snapshot.
    final_vars, final_vers, _ = snapshots[-1]
    tc.assertEqual(result["vars"], final_vars)
    tc.assertEqual(result["versions"], final_vers)

    # 2. Verify committed events belong strictly to committed txs in commit order.
    last_ev_seq = 0
    for ev in result["events"]:
        tx_id = ev["tx_id"]
        tc.assertEqual(txs[tx_id]["status"], "committed")
        tc.assertEqual(ev["commit_seq"], txs[tx_id]["commit_seq"])
        tc.assertEqual(ev["tick"], txs[tx_id]["commit_tick"])
        tc.assertGreaterEqual(ev["commit_seq"], last_ev_seq)
        last_ev_seq = ev["commit_seq"]

    # 3. Verify transaction fields and strict opacity across EVERY attempt (incl. aborted/cancelled).
    terminal = {"committed", "aborted", "cancelled", "timed_out"}
    counts = {"committed": 0, "aborted": 0, "cancelled": 0, "timed_out": 0}
    for tx_id, tx in txs.items():
        st = tx["status"]
        tc.assertIn(st, terminal | {"waiting", "incomplete"})
        if st in counts:
            counts[st] += 1
            tc.assertIsNotNone(tx["terminal_tick"])
        else:
            tc.assertIsNone(tx["terminal_tick"])
        if st == "committed":
            tc.assertIsNotNone(tx["commit_seq"])
            tc.assertIsNotNone(tx["commit_tick"])
            tc.assertIn(tx_id, seen_committed_txs)
        else:
            tc.assertIsNone(tx["commit_seq"])
            tc.assertIsNone(tx["commit_tick"])
            tc.assertEqual(tx["read_set"], {})
            tc.assertEqual(tx["write_set"], {})

        # Group observations by attempt and verify each attempt's tvar reads match a single snapshot.
        by_attempt: Dict[int, List[Dict[str, Any]]] = {}
        for obs in tx["observations"]:
            by_attempt.setdefault(obs["attempt"], []).append(obs)
        for attempt, obs_list in by_attempt.items():
            tc.assertGreaterEqual(attempt, 1)
            tvar_obs = []
            for obs in obs_list:
                if obs["source"] == "write_set":
                    tc.assertIsNone(obs["version"])
                else:
                    tc.assertEqual(obs["source"], "tvar")
                    tc.assertIsInstance(obs["version"], int)
                    tvar_obs.append(obs)
            if not tvar_obs:
                continue
            max_tick = max(o["tick"] for o in tvar_obs)
            # Check each observation matches the exact live committed snapshot before its tick,
            # and all observations in the attempt agree simultaneously with the snapshot at max_tick
            # (allowing read-only commits between reads without false positives).
            def live_seq_before(t: int) -> int:
                seq = 0
                for s_idx, (_, _, s_tick) in enumerate(snapshots):
                    if s_tick < t:
                        seq = s_idx
                    else:
                        break
                return seq

            for o in tvar_obs:
                svars, svers, _ = snapshots[live_seq_before(o["tick"])]
                tc.assertEqual(
                    svers[o["var"]],
                    o["version"],
                    f"Version mismatch for {tx_id} attempt {attempt}: {o}",
                )
                tc.assertEqual(
                    svars[o["var"]],
                    o["value"],
                    f"Value mismatch for {tx_id} attempt {attempt}: {o}",
                )
            svars_end, svers_end, _ = snapshots[live_seq_before(max_tick)]
            tc.assertTrue(
                all(
                    svers_end[o["var"]] == o["version"] and svars_end[o["var"]] == o["value"]
                    for o in tvar_obs
                ),
                f"Opacity violation for {tx_id} attempt {attempt}: {tvar_obs}",
            )

    # 4. Watchlists & stats hygiene.
    tc.assertEqual(stats["dangling_watchers"], [])
    tc.assertEqual(stats["ghost_wakeups"], 0)
    total_watchers = 0
    for var, waiters in result["watchlists"].items():
        tc.assertEqual(len(waiters), len(set(waiters)), f"Duplicate watcher on {var}")
        for wid in waiters:
            tc.assertEqual(txs[wid]["status"], "waiting")
        total_watchers += len(waiters)
    tc.assertEqual(stats["active_watchers_at_end"], total_watchers)
    for k, v in counts.items():
        tc.assertEqual(stats[k], v)
    tc.assertEqual(stats["total_conflict_retries"], sum(t["conflict_retries"] for t in txs.values()))
    tc.assertEqual(stats["total_parks"], sum(t["parks"] for t in txs.values()))
    tc.assertEqual(stats["total_stale_retries"], sum(t["stale_retries"] for t in txs.values()))

    # 5. JSON serializability round-trip.
    encoded = json.dumps(result, sort_keys=True)
    tc.assertEqual(json.loads(encoded), result)

    # 6. Strict real-time ordering across non-overlapping committed transactions.
    tx_meta = {str(t["id"]): t for t in workload.get("transactions") or []}
    for c1 in commits:
        for c2 in commits:
            if c1["tick"] < tx_meta[c2["tx_id"]].get("submit_at", 0):
                tc.assertLess(c1["commit_seq"], c2["commit_seq"])

    return snapshots


class TestIsolationAndOpacity(unittest.TestCase):
    def test_no_dirty_reads_and_buffered_writes(self) -> None:
        workload = {
            "vars": {"x": 10, "observed": None},
            "config": {"max_ticks": 50, "quantum": 1},
            "transactions": [
                {
                    "id": "writer",
                    "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "x", "val": 999},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "abort", "reason": "rollback"},
                    ],
                },
                {
                    "id": "reader",
                    "submit_at": 0,
                    "ops": [
                        {"op": "noop"},
                        {"op": "read", "var": "x", "into": "vx"},
                        {"op": "write", "var": "observed", "val": "$vx"},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"], {"x": 10, "observed": 10})
        self.assertEqual(res["versions"], {"x": 0, "observed": 1})
        self.assertEqual(res["transactions"]["writer"]["status"], "aborted")
        self.assertEqual(res["transactions"]["writer"]["abort_reason"], "rollback")
        self.assertEqual(res["transactions"]["reader"]["status"], "committed")

    def test_opacity_prevents_torn_read_pair(self) -> None:
        # tx_obs reads a (10), yields; tx_upd atomically updates a=20, b=20 and commits.
        # tx_obs must validate read_set BEFORE reading b, so it never observes (a=10, b=20).
        workload = {
            "vars": {"a": 10, "b": 10, "bad": 0},
            "config": {"max_ticks": 100, "quantum": 1},
            "transactions": [
                {
                    "id": "tx_obs",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {
                            "op": "if",
                            "cond": ["!=", "$va", "$vb"],
                            "then": [{"op": "write", "var": "bad", "val": 1}],
                        },
                        {"op": "assert", "cond": ["==", "$va", "$vb"], "msg": "torn read"},
                    ],
                },
                {
                    "id": "tx_upd",
                    "submit_at": 0,
                    "priority": -1,
                    "ops": [
                        {"op": "write", "var": "a", "val": 20},
                        {"op": "write", "var": "b", "val": 20},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["bad"], 0)
        self.assertEqual(res["transactions"]["tx_obs"]["status"], "committed")
        self.assertGreaterEqual(res["transactions"]["tx_obs"]["conflict_retries"], 1)

    def test_ryow_preserves_read_set_conflict_check(self) -> None:
        workload = {
            "vars": {"x": 1, "y": 0},
            "config": {"max_ticks": 50, "quantum": 1},
            "transactions": [
                {
                    "id": "t1",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "x", "into": "v0"},
                        {"op": "write", "var": "x", "val": ["+", "$v0", 10]},
                        {"op": "read", "var": "x", "into": "v1"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "write", "var": "y", "val": "$v1"},
                    ],
                },
                {
                    "id": "t2",
                    "submit_at": 0,
                    "priority": -1,
                    "ops": [
                        {"op": "write", "var": "x", "val": 100},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"], {"x": 110, "y": 110})
        self.assertEqual(res["versions"], {"x": 2, "y": 1})
        self.assertGreaterEqual(res["transactions"]["t1"]["conflict_retries"], 1)
        ryow_obs = [o for o in res["transactions"]["t1"]["observations"] if o["source"] == "write_set"]
        self.assertTrue(ryow_obs)
        self.assertTrue(all(o["version"] is None for o in ryow_obs))

    def test_falsy_values_and_deep_copy_isolation(self) -> None:
        workload = {
            "vars": {"n": None, "f": False, "z": 0, "s": "", "lst": [1, {"k": [2]}]},
            "transactions": [
                {
                    "id": "t_falsy",
                    "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "n", "val": 5},
                        {"op": "read", "var": "n", "into": "rn"},
                        {"op": "write", "var": "n", "val": None},
                        {"op": "read", "var": "n", "into": "rn2"},
                        {"op": "assert", "cond": ["==", "$rn2", None], "msg": "none ryow failed"},
                        {"op": "write", "var": "f", "val": True},
                        {"op": "write", "var": "f", "val": False},
                        {"op": "read", "var": "f", "into": "rf"},
                        {"op": "assert", "cond": ["==", "$rf", False], "msg": "false ryow failed"},
                        {"op": "read", "var": "z", "into": "rz"},
                        {"op": "write", "var": "z", "val": 0},  # silent write still bumps version
                        {"op": "read", "var": "s", "into": "rs"},
                        {"op": "write", "var": "s", "val": ""},
                        {"op": "read", "var": "lst", "into": "rl"},
                        {"op": "write", "var": "lst", "val": ["append", "$rl", 3]},
                        {"op": "emit", "event": "done", "data": {"rn": "$rn", "lst": "$rl"}},
                    ],
                }
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["z"], 0)
        self.assertEqual(res["versions"]["z"], 1)
        self.assertEqual(res["versions"]["s"], 1)
        self.assertEqual(res["vars"]["lst"], [1, {"k": [2]}, 3])
        self.assertEqual(res["events"][0]["data"]["lst"], [1, {"k": [2]}])

    def test_empty_tx_commits(self) -> None:
        workload = {
            "vars": {"x": 1},
            "transactions": [{"id": "empty", "submit_at": 0, "ops": []}],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["transactions"]["empty"]["status"], "committed")
        self.assertEqual(res["transactions"]["empty"]["read_set"], {})
        self.assertEqual(res["transactions"]["empty"]["write_set"], {})
        self.assertEqual(res["versions"], {"x": 0})


class TestConflictsAndRollback(unittest.TestCase):
    def test_lost_update_prevention(self) -> None:
        workload = {
            "vars": {"c": 0},
            "config": {"max_ticks": 100, "quantum": 1},
            "transactions": [
                {
                    "id": f"inc_{i}",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "c", "into": "v"},
                        {"op": "noop"},
                        {"op": "write", "var": "c", "val": ["+", "$v", 1]},
                        {"op": "emit", "event": "inc", "data": {"tx": f"inc_{i}"}},
                    ],
                }
                for i in range(6)
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["c"], 6)
        self.assertEqual(res["versions"]["c"], 6)
        self.assertEqual(res["stats"]["committed"], 6)
        self.assertEqual(len(res["events"]), 6)
        self.assertGreater(res["stats"]["total_conflict_retries"], 0)

    def test_write_skew_prevention(self) -> None:
        # Two doctors on call; invariant requires at least 1 remains on call.
        workload = {
            "vars": {"d1": 1, "d2": 1},
            "config": {"max_ticks": 100, "quantum": 1},
            "transactions": [
                {
                    "id": "leave_d1",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "d1", "into": "a"},
                        {"op": "read", "var": "d2", "into": "b"},
                        {"op": "assert", "cond": [">", ["+", "$a", "$b"], 1], "msg": "last doctor"},
                        {"op": "write", "var": "d1", "val": 0},
                        {"op": "emit", "event": "left", "data": {"doc": "d1"}},
                    ],
                },
                {
                    "id": "leave_d2",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "d1", "into": "a"},
                        {"op": "read", "var": "d2", "into": "b"},
                        {"op": "assert", "cond": [">", ["+", "$a", "$b"], 1], "msg": "last doctor"},
                        {"op": "write", "var": "d2", "val": 0},
                        {"op": "emit", "event": "left", "data": {"doc": "d2"}},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["d1"] + res["vars"]["d2"], 1)
        self.assertEqual(res["stats"]["committed"], 1)
        self.assertEqual(res["stats"]["aborted"], 1)
        self.assertEqual(len(res["events"]), 1)

    def test_zero_leaked_events_on_retry_abort_assert_cancel_deadline(self) -> None:
        workload = {
            "vars": {"x": 0},
            "config": {"max_ticks": 100, "quantum": 1},
            "transactions": [
                {
                    "id": "t_abort",
                    "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "x", "val": 11},
                        {"op": "emit", "event": "bad_abort"},
                        {"op": "abort", "reason": "nope"},
                    ],
                },
                {
                    "id": "t_assert",
                    "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "x", "val": 22},
                        {"op": "emit", "event": "bad_assert"},
                        {"op": "assert", "cond": False, "msg": "boom"},
                    ],
                },
                {
                    "id": "t_cancel",
                    "submit_at": 0,
                    "cancel_at": 5,
                    "ops": [
                        {"op": "write", "var": "x", "val": 33},
                        {"op": "emit", "event": "bad_cancel"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "noop"},
                    ],
                },
                {
                    "id": "t_timeout",
                    "submit_at": 0,
                    "deadline": 6,
                    "ops": [
                        {"op": "write", "var": "x", "val": 44},
                        {"op": "emit", "event": "bad_timeout"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "noop"},
                    ],
                },
                {
                    "id": "t_retry_win",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "x", "into": "vx"},
                        {"op": "emit", "event": "good_win", "data": {"vx": "$vx"}},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "write", "var": "x", "val": ["+", "$vx", 1]},
                    ],
                },
                {
                    "id": "t_fast",
                    "submit_at": 1,
                    "priority": 10,
                    "ops": [
                        {"op": "read", "var": "x", "into": "vx"},
                        {"op": "write", "var": "x", "val": ["+", "$vx", 10]},
                        {"op": "emit", "event": "good_fast"},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["x"], 11)
        self.assertEqual(sorted(e["event"] for e in res["events"]), ["good_fast", "good_win"])


class TestAntiStarvation(unittest.TestCase):
    def test_long_tx_commits_under_writer_storm(self) -> None:
        txs: List[Dict[str, Any]] = [
            {
                "id": "tx_long",
                "submit_at": 0,
                "ops": (
                    [{"op": "read", "var": "k", "into": "vk"}]
                    + [{"op": "noop"} for _ in range(8)]
                    + [{"op": "write", "var": "k", "val": ["+", "$vk", 100]}]
                ),
            }
        ]
        for i in range(15):
            txs.append({
                "id": f"w_{i:02d}",
                "submit_at": i,
                "ops": [
                    {"op": "read", "var": "k", "into": "vk"},
                    {"op": "write", "var": "k", "val": ["+", "$vk", 1]},
                ],
            })
        workload = {
            "vars": {"k": 0},
            "config": {"max_ticks": 300, "quantum": 1, "starvation_threshold": 2},
            "transactions": txs,
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["k"], 115)
        self.assertEqual(res["stats"]["committed"], 16)
        self.assertLessEqual(res["transactions"]["tx_long"]["conflict_retries"], 3)

    def test_reservation_tie_break_order(self) -> None:
        # Three long txs collide with a fast writer until starved; tie-break is (-priority, submit_at, tx_id).
        workload = {
            "vars": {"k": 0, "order": []},
            "config": {"max_ticks": 200, "quantum": 1, "starvation_threshold": 1},
            "transactions": [
                {
                    "id": "b_low",
                    "submit_at": 0,
                    "priority": 1,
                    "ops": [
                        {"op": "read", "var": "k", "into": "vk"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "read", "var": "order", "into": "o"},
                        {"op": "write", "var": "order", "val": ["append", "$o", "b_low"]},
                    ],
                },
                {
                    "id": "a_hi",
                    "submit_at": 0,
                    "priority": 5,
                    "ops": [
                        {"op": "read", "var": "k", "into": "vk"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "read", "var": "order", "into": "o"},
                        {"op": "write", "var": "order", "val": ["append", "$o", "a_hi"]},
                    ],
                },
                {
                    "id": "c_hi",
                    "submit_at": 0,
                    "priority": 5,
                    "ops": [
                        {"op": "read", "var": "k", "into": "vk"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "read", "var": "order", "into": "o"},
                        {"op": "write", "var": "order", "val": ["append", "$o", "c_hi"]},
                    ],
                },
                {
                    "id": "disruptor",
                    "submit_at": 0,
                    "priority": 10,
                    "ops": [
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "write", "var": "k", "val": 1},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["stats"]["committed"], 4)
        self.assertEqual(res["vars"]["order"], ["a_hi", "c_hi", "b_low"])

    def test_starved_tx_releases_reservation_on_retry_park(self) -> None:
        # tx_wait gets starved by bump1, acquires reservation, checks gate==1 -> retries and MUST release reservation
        # so opener can set gate=1 and wake tx_wait!
        workload = {
            "vars": {"k": 0, "gate": 0, "done": 0},
            "config": {"max_ticks": 100, "quantum": 1, "starvation_threshold": 1},
            "transactions": [
                {
                    "id": "tx_wait",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "k", "into": "vk"},
                        {"op": "noop"},
                        {"op": "noop"},
                        {"op": "read", "var": "gate", "into": "g"},
                        {
                            "op": "if",
                            "cond": ["==", "$g", 0],
                            "then": [{"op": "retry"}],
                        },
                        {"op": "write", "var": "done", "val": 1},
                    ],
                },
                {
                    "id": "bump1",
                    "submit_at": 0,
                    "priority": 5,
                    "ops": [
                        {"op": "noop"},
                        {"op": "write", "var": "k", "val": 1},
                    ],
                },
                {
                    "id": "opener",
                    "submit_at": 8,
                    "ops": [
                        {"op": "write", "var": "gate", "val": 1},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["done"], 1)
        self.assertEqual(res["transactions"]["tx_wait"]["status"], "committed")
        self.assertGreaterEqual(res["transactions"]["tx_wait"]["conflict_retries"], 1)
        self.assertGreaterEqual(res["transactions"]["tx_wait"]["parks"], 1)

    def test_reserved_tx_cancelled_releases_reservation(self) -> None:
        workload = {
            "vars": {"k": 0, "other": 0},
            "config": {"max_ticks": 50, "quantum": 1, "starvation_threshold": 1},
            "transactions": [
                {
                    "id": "tx_res",
                    "submit_at": 0,
                    "cancel_at": 8,
                    "ops": (
                        [{"op": "read", "var": "k", "into": "vk"}]
                        + [{"op": "noop"} for _ in range(10)]
                        + [{"op": "write", "var": "k", "val": 99}]
                    ),
                },
                {
                    "id": "bump",
                    "submit_at": 0,
                    "priority": 10,
                    "ops": [{"op": "write", "var": "k", "val": 1}],
                },
                {
                    "id": "after",
                    "submit_at": 4,
                    "ops": [{"op": "write", "var": "other", "val": 7}],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["transactions"]["tx_res"]["status"], "cancelled")
        self.assertEqual(res["transactions"]["after"]["status"], "committed")
        self.assertEqual(res["vars"], {"k": 1, "other": 7})


class TestRetryAndOrElse(unittest.TestCase):
    def test_producer_consumer_blocking_retry(self) -> None:
        workload = {
            "vars": {"q": [], "got": None},
            "config": {"max_ticks": 50, "quantum": 1},
            "transactions": [
                {
                    "id": "consumer",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "q", "into": "vq"},
                        {
                            "op": "if",
                            "cond": ["==", ["len", "$vq"], 0],
                            "then": [{"op": "retry"}],
                        },
                        {"op": "write", "var": "got", "val": ["head", "$vq"]},
                        {"op": "write", "var": "q", "val": ["tail", "$vq"]},
                    ],
                },
                {
                    "id": "producer",
                    "submit_at": 10,
                    "ops": [
                        {"op": "read", "var": "q", "into": "vq"},
                        {"op": "write", "var": "q", "val": ["append", "$vq", "msg1"]},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"], {"q": [], "got": "msg1"})
        self.assertEqual(res["transactions"]["consumer"]["parks"], 1)
        self.assertEqual(res["stats"]["active_watchers_at_end"], 0)

    def test_stale_retry_prevents_lost_wakeup(self) -> None:
        # consumer reads q=[], yields; producer pushes "hi" and commits;
        # consumer hits retry while read_set is stale -> MUST stale_retry instead of parking!
        workload = {
            "vars": {"q": [], "got": None},
            "config": {"max_ticks": 50, "quantum": 1},
            "transactions": [
                {
                    "id": "consumer",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "q", "into": "vq"},
                        {
                            "op": "if",
                            "cond": ["==", ["len", "$vq"], 0],
                            "then": [
                                {"op": "noop"},
                                {"op": "noop"},
                                {"op": "retry"},
                            ],
                        },
                        {"op": "write", "var": "got", "val": ["head", "$vq"]},
                    ],
                },
                {
                    "id": "producer",
                    "submit_at": 1,
                    "priority": 10,
                    "ops": [
                        {"op": "write", "var": "q", "val": ["lit", ["hi"]]},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["got"], "hi")
        self.assertEqual(res["transactions"]["consumer"]["parks"], 0)
        self.assertEqual(res["transactions"]["consumer"]["stale_retries"], 1)

    def test_multi_var_wakeup_unsubscribes_all(self) -> None:
        workload = {
            "vars": {"a": 0, "b": 0, "got": None},
            "config": {"max_ticks": 60, "quantum": 1},
            "transactions": [
                {
                    "id": "waiter",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {
                            "op": "if",
                            "cond": ["and", ["==", "$va", 0], ["==", "$vb", 0]],
                            "then": [{"op": "retry"}],
                        },
                        {"op": "write", "var": "got", "val": ["+", "$va", "$vb"]},
                    ],
                },
                {
                    "id": "set_a",
                    "submit_at": 8,
                    "ops": [{"op": "write", "var": "a", "val": 42}],
                },
                {
                    "id": "set_b",
                    "submit_at": 20,
                    "ops": [{"op": "write", "var": "b", "val": 99}],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["got"], 42)
        self.assertEqual(res["transactions"]["waiter"]["parks"], 1)
        self.assertEqual(res["watchlists"], {"a": [], "b": [], "got": []})

    def test_empty_read_set_retry_parks_until_quiescence(self) -> None:
        workload = {
            "vars": {"x": 1},
            "config": {"max_ticks": 50, "quantum": 1},
            "transactions": [
                {"id": "forever", "submit_at": 0, "ops": [{"op": "retry"}]},
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["transactions"]["forever"]["status"], "waiting")
        self.assertEqual(res["transactions"]["forever"]["parks"], 1)
        self.assertLess(res["stats"]["ticks"], 10)  # quiesced early

    def test_or_else_checkpoint_rollback_and_union_wait(self) -> None:
        workload = {
            "vars": {"ch1": 0, "ch2": 0, "out": 0, "keep": 0},
            "config": {"max_ticks": 80, "quantum": 1},
            "transactions": [
                {
                    "id": "consumer",
                    "submit_at": 0,
                    "ops": [
                        {"op": "set", "into": "tag", "val": "outer"},
                        {"op": "write", "var": "keep", "val": 1},
                        {"op": "emit", "event": "e_outer"},
                        {
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": "ch1", "into": "v1"},
                                {"op": "set", "into": "tag", "val": "first"},
                                {"op": "write", "var": "keep", "val": 999},
                                {"op": "write", "var": "out", "val": 999},
                                {"op": "emit", "event": "e_first"},
                                {
                                    "op": "if",
                                    "cond": ["==", "$v1", 0],
                                    "then": [{"op": "retry"}],
                                },
                                {"op": "write", "var": "out", "val": "$v1"},
                            ],
                            "second": [
                                {"op": "assert", "cond": ["==", "$tag", "outer"], "msg": "locals not restored"},
                                {"op": "read", "var": "keep", "into": "rk"},
                                {"op": "assert", "cond": ["==", "$rk", 1], "msg": "write_set not restored"},
                                {"op": "read", "var": "ch2", "into": "v2"},
                                {
                                    "op": "if",
                                    "cond": ["==", "$v2", 0],
                                    "then": [{"op": "retry"}],
                                },
                                {"op": "write", "var": "out", "val": "$v2"},
                                {"op": "emit", "event": "e_second"},
                            ],
                        },
                    ],
                },
                {
                    "id": "prod_ch1",
                    "submit_at": 25,
                    "ops": [{"op": "write", "var": "ch1", "val": 77}],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"], {"ch1": 77, "ch2": 0, "out": 77, "keep": 999})
        self.assertEqual(res["transactions"]["consumer"]["parks"], 1)
        self.assertEqual([e["event"] for e in res["events"]], ["e_outer", "e_first"])

    def test_or_else_second_branch_runs_and_skips_first_emits(self) -> None:
        workload = {
            "vars": {"ch1": 0, "ch2": 55, "out": 0, "x": 10},
            "config": {"max_ticks": 80, "quantum": 1},
            "transactions": [
                {
                    "id": "tx",
                    "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "x", "val": 11},
                        {"op": "emit", "event": "e0"},
                        {
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": "ch1", "into": "v1"},
                                {"op": "set", "into": "tmp_only_first", "val": 123},
                                {"op": "write", "var": "x", "val": 99},
                                {"op": "write", "var": "out", "val": 99},
                                {"op": "emit", "event": "e1_discarded"},
                                {"op": "retry"},
                            ],
                            "second": [
                                {"op": "read", "var": "ch2", "into": "v2"},
                                {"op": "write", "var": "out", "val": "$v2"},
                                {"op": "emit", "event": "e2"},
                            ],
                        },
                    ],
                }
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"], {"ch1": 0, "ch2": 55, "out": 55, "x": 11})
        self.assertEqual([e["event"] for e in res["events"]], ["e0", "e2"])
        self.assertEqual(res["transactions"]["tx"]["read_set"], {"ch1": 0, "ch2": 0})

    def test_nested_or_else_union_watch_and_stale_checks(self) -> None:
        # Three nested channels: a, b, c. First run parks on all 3. Updating b wakes it and picks b!
        workload = {
            "vars": {"a": 0, "b": 0, "c": 0, "out": 0, "scratch": 0},
            "config": {"max_ticks": 120, "quantum": 2},
            "transactions": [
                {
                    "id": "t_nest",
                    "submit_at": 0,
                    "ops": [
                        {"op": "set", "into": "r", "val": "top"},
                        {
                            "op": "or_else",
                            "first": [
                                {"op": "set", "into": "r", "val": "mid"},
                                {"op": "write", "var": "scratch", "val": 1},
                                {
                                    "op": "or_else",
                                    "first": [
                                        {"op": "read", "var": "a", "into": "va"},
                                        {"op": "set", "into": "r", "val": "inner"},
                                        {"op": "write", "var": "scratch", "val": 2},
                                        {"op": "emit", "event": "e_inner"},
                                        {
                                            "op": "if",
                                            "cond": ["==", "$va", 0],
                                            "then": [{"op": "retry"}],
                                        },
                                        {"op": "write", "var": "out", "val": "$va"},
                                    ],
                                    "second": [
                                        {"op": "assert", "cond": ["==", "$r", "mid"], "msg": "mid r"},
                                        {"op": "read", "var": "b", "into": "vb"},
                                        {"op": "emit", "event": "e_mid"},
                                        {
                                            "op": "if",
                                            "cond": ["==", "$vb", 0],
                                            "then": [{"op": "retry"}],
                                        },
                                        {"op": "write", "var": "out", "val": "$vb"},
                                    ],
                                },
                            ],
                            "second": [
                                {"op": "assert", "cond": ["==", "$r", "top"], "msg": "top r"},
                                {"op": "read", "var": "c", "into": "vc"},
                                {"op": "emit", "event": "e_top"},
                                {
                                    "op": "if",
                                    "cond": ["==", "$vc", 0],
                                    "then": [{"op": "retry"}],
                                },
                                {"op": "write", "var": "out", "val": "$vc"},
                            ],
                        },
                    ],
                },
                {
                    "id": "wake_b",
                    "submit_at": 25,
                    "ops": [{"op": "write", "var": "b", "val": 222}],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["out"], 222)
        self.assertEqual(res["vars"]["scratch"], 1)
        self.assertEqual(res["transactions"]["t_nest"]["parks"], 1)
        self.assertEqual([e["event"] for e in res["events"]], ["e_mid"])
        self.assertEqual(res["watchlists"], {"a": [], "b": [], "c": [], "out": [], "scratch": []})

    def test_or_else_abort_and_assert_and_opacity_never_fallback(self) -> None:
        # 1. abort & assert never fall back to second
        for fail_op in (
            {"op": "abort", "reason": "explicit"},
            {"op": "assert", "cond": False, "msg": "failed"},
        ):
            workload = {
                "vars": {"out": 0},
                "transactions": [
                    {
                        "id": "t",
                        "submit_at": 0,
                        "ops": [
                            {
                                "op": "or_else",
                                "first": [
                                    {"op": "write", "var": "out", "val": 1},
                                    {"op": "emit", "event": "bad"},
                                    fail_op,
                                ],
                                "second": [
                                    {"op": "write", "var": "out", "val": 2},
                                    {"op": "emit", "event": "should_not_run"},
                                ],
                            }
                        ],
                    }
                ],
            }
            res = engine.run(workload)
            assert_invariants_and_opacity(self, workload, res)
            self.assertEqual(res["transactions"]["t"]["status"], "aborted")
            self.assertEqual(res["vars"]["out"], 0)
            self.assertEqual(res["events"], [])

        # 2. Opacity conflict inside first never falls back to second
        workload = {
            "vars": {"a": 0, "b": 0, "out": 0},
            "config": {"max_ticks": 80, "quantum": 1},
            "transactions": [
                {
                    "id": "t_or",
                    "submit_at": 0,
                    "ops": [
                        {
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": "a", "into": "va"},
                                {"op": "noop"},
                                {"op": "noop"},
                                {"op": "read", "var": "b", "into": "vb"},
                                {"op": "write", "var": "out", "val": ["+", "$va", "$vb"]},
                            ],
                            "second": [
                                {"op": "write", "var": "out", "val": 999},
                            ],
                        }
                    ],
                },
                {
                    "id": "upd_a",
                    "submit_at": 1,
                    "priority": 10,
                    "ops": [{"op": "write", "var": "a", "val": 5}],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["out"], 5)
        self.assertGreaterEqual(res["transactions"]["t_or"]["conflict_retries"], 1)

    def test_or_else_union_read_set_stale_retry_in_second(self) -> None:
        # `first` reads `a`, retries; while entering `second`, `a` updates; `second` hits top-level retry -> stale_retry!
        workload = {
            "vars": {"a": 0, "done": 0},
            "config": {"max_ticks": 60, "quantum": 1},
            "transactions": [
                {
                    "id": "t_or",
                    "submit_at": 0,
                    "ops": [
                        {
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": "a", "into": "va"},
                                {
                                    "op": "if",
                                    "cond": ["==", "$va", 0],
                                    "then": [{"op": "retry"}],
                                },
                                {"op": "write", "var": "done", "val": "$va"},
                            ],
                            "second": [
                                {"op": "noop"},
                                {"op": "noop"},
                                {"op": "retry"},
                            ],
                        }
                    ],
                },
                {
                    "id": "upd_a",
                    "submit_at": 2,
                    "priority": 10,
                    "ops": [{"op": "write", "var": "a", "val": 8}],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"]["done"], 8)
        self.assertEqual(res["transactions"]["t_or"]["stale_retries"], 1)
        self.assertEqual(res["transactions"]["t_or"]["parks"], 0)

    def test_or_else_empty_first_and_empty_second(self) -> None:
        workload = {
            "vars": {"x": 0, "y": 0},
            "transactions": [
                {
                    "id": "t1",
                    "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "x", "val": 3},
                        {
                            "op": "or_else",
                            "first": [],
                            "second": [{"op": "write", "var": "x", "val": 99}],
                        },
                        {
                            "op": "or_else",
                            "first": [{"op": "write", "var": "x", "val": 88}, {"op": "retry"}],
                            "second": [],
                        },
                        {"op": "write", "var": "y", "val": 4},
                    ],
                }
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"], {"x": 3, "y": 4})

    def test_or_else_blind_ryow_not_added_to_read_set(self) -> None:
        # `first` writes `x` (without reading `x` globally), reads `x` via RYOW, retries.
        # `x` MUST NOT be in watched_vars when parked!
        workload = {
            "vars": {"x": 0, "y": 0},
            "config": {"max_ticks": 30, "quantum": 1},
            "transactions": [
                {
                    "id": "t1",
                    "submit_at": 0,
                    "ops": [
                        {
                            "op": "or_else",
                            "first": [
                                {"op": "write", "var": "x", "val": 99},
                                {"op": "read", "var": "x", "into": "vx"},
                                {"op": "retry"},
                            ],
                            "second": [
                                {"op": "read", "var": "y", "into": "vy"},
                                {"op": "retry"},
                            ],
                        }
                    ],
                }
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["transactions"]["t1"]["status"], "waiting")
        self.assertEqual(res["watchlists"], {"x": [], "y": ["t1"]})


class TestCancellationDeadlinesAndQuiescence(unittest.TestCase):
    def test_cancel_and_deadline_all_four_states(self) -> None:
        workload = {
            "vars": {"a": 0, "b": 0},
            "config": {"max_ticks": 60, "quantum": 1},
            "transactions": [
                # pending -> cancelled before submit_at
                {
                    "id": "c_pending",
                    "submit_at": 10,
                    "cancel_at": 3,
                    "ops": [{"op": "write", "var": "a", "val": 1}],
                },
                # ready -> cancelled on submit_at
                {
                    "id": "c_ready",
                    "submit_at": 4,
                    "cancel_at": 4,
                    "ops": [{"op": "write", "var": "a", "val": 2}],
                },
                # running -> cancelled mid-flight
                {
                    "id": "c_running",
                    "submit_at": 0,
                    "cancel_at": 3,
                    "ops": [
                        {"op": "write", "var": "a", "val": 3},
                        {"op": "emit", "event": "never"},
                        {"op": "noop"},
                        {"op": "noop"},
                    ],
                },
                # waiting -> cancelled while watching both a and b
                {
                    "id": "c_waiting",
                    "submit_at": 0,
                    "cancel_at": 15,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "retry"},
                    ],
                },
                # pending -> timed_out before submit_at
                {
                    "id": "d_pending",
                    "submit_at": 12,
                    "deadline": 2,
                    "ops": [{"op": "write", "var": "b", "val": 1}],
                },
                # waiting -> timed_out while watching a and b
                {
                    "id": "d_waiting",
                    "submit_at": 0,
                    "deadline": 18,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "retry"},
                    ],
                },
                # cancel_at == deadline -> cancelled takes precedence
                {
                    "id": "both_same_tick",
                    "submit_at": 5,
                    "cancel_at": 5,
                    "deadline": 5,
                    "ops": [{"op": "write", "var": "b", "val": 9}],
                },
                # writer runs after both waiting txs are cleaned up -> zero ghost wakeups!
                {
                    "id": "late_writer",
                    "submit_at": 25,
                    "ops": [
                        {"op": "write", "var": "a", "val": 42},
                        {"op": "write", "var": "b", "val": 43},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        assert_invariants_and_opacity(self, workload, res)
        self.assertEqual(res["vars"], {"a": 42, "b": 43})
        for tid in ("c_pending", "c_ready", "c_running", "c_waiting", "both_same_tick"):
            self.assertEqual(res["transactions"][tid]["status"], "cancelled")
        for tid in ("d_pending", "d_waiting"):
            self.assertEqual(res["transactions"][tid]["status"], "timed_out")
        self.assertEqual(res["transactions"]["c_pending"]["attempts"], 0)
        self.assertEqual(res["transactions"]["c_ready"]["attempts"], 0)
        self.assertEqual(res["transactions"]["d_pending"]["attempts"], 0)
        self.assertEqual(res["transactions"]["c_waiting"]["terminal_tick"], 15)
        self.assertEqual(res["transactions"]["d_waiting"]["terminal_tick"], 18)
        self.assertEqual(res["events"], [])
        self.assertEqual(res["stats"]["ghost_wakeups"], 0)
        self.assertEqual(res["stats"]["dangling_watchers"], [])
        self.assertEqual(res["stats"]["active_watchers_at_end"], 0)

    def test_max_ticks_zero_and_boundary_deadline(self) -> None:
        w0 = {
            "vars": {"x": 1},
            "config": {"max_ticks": 0},
            "transactions": [{"id": "t", "submit_at": 0, "ops": [{"op": "write", "var": "x", "val": 2}]}],
        }
        r0 = engine.run(w0)
        assert_invariants_and_opacity(self, w0, r0)
        self.assertEqual(r0["stats"]["ticks"], 0)
        self.assertEqual(r0["transactions"]["t"]["status"], "incomplete")

        # deadline == max_ticks must NOT fire because ticks are 0..max_ticks-1.
        wb = {
            "vars": {"x": 1},
            "config": {"max_ticks": 5},
            "transactions": [{"id": "t", "submit_at": 0, "deadline": 5, "ops": [{"op": "read", "var": "x", "into": "v"}, {"op": "retry"}]}],
        }
        rb = engine.run(wb)
        assert_invariants_and_opacity(self, wb, rb)
        self.assertEqual(rb["transactions"]["t"]["status"], "waiting")
        self.assertEqual(rb["watchlists"], {"x": ["t"]})


class TestDeterminismAndStress(unittest.TestCase):
    def test_randomized_transfers_and_waiters_stress(self) -> None:
        for seed in (1, 7, 42, 99):
            rng = random.Random(seed)
            accounts = ["a0", "a1", "a2", "a3"]
            init_vars = {a: 100 for a in accounts}
            init_total = sum(init_vars.values())
            txs: List[Dict[str, Any]] = []

            for i in range(28):
                src, dst = rng.sample(accounts, 2)
                amt = rng.randint(5, 40)
                submit_at = rng.randint(0, 18)
                priority = rng.randint(-1, 2)
                kind = rng.choice(["transfer", "transfer_wait", "or_else_transfer", "read_check"])
                cancel_at = submit_at + rng.randint(5, 35) if rng.random() < 0.18 else None
                deadline = submit_at + rng.randint(6, 40) if rng.random() < 0.18 else None

                if kind == "transfer":
                    ops = [
                        {"op": "read", "var": src, "into": "vs"},
                        {"op": "read", "var": dst, "into": "vd"},
                        {"op": "assert", "cond": [">=", "$vs", amt], "msg": "nsf"},
                        {"op": "write", "var": src, "val": ["-", "$vs", amt]},
                        {"op": "write", "var": dst, "val": ["+", "$vd", amt]},
                        {"op": "emit", "event": "xfer", "data": {"src": src, "dst": dst, "amt": amt}},
                    ]
                elif kind == "transfer_wait":
                    ops = [
                        {"op": "read", "var": src, "into": "vs"},
                        {"op": "if", "cond": ["<", "$vs", amt], "then": [{"op": "retry"}]},
                        {"op": "read", "var": dst, "into": "vd"},
                        {"op": "write", "var": src, "val": ["-", "$vs", amt]},
                        {"op": "write", "var": dst, "val": ["+", "$vd", amt]},
                        {"op": "emit", "event": "wxfer", "data": {"src": src, "dst": dst, "amt": amt}},
                    ]
                elif kind == "or_else_transfer":
                    alt_src = rng.choice([a for a in accounts if a != dst])
                    ops = [
                        {
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": src, "into": "vs"},
                                {"op": "write", "var": src, "val": ["-", "$vs", amt]},
                                {"op": "emit", "event": "tentative_first"},
                                {"op": "if", "cond": ["<", "$vs", amt], "then": [{"op": "retry"}]},
                                {"op": "read", "var": dst, "into": "vd"},
                                {"op": "write", "var": dst, "val": ["+", "$vd", amt]},
                            ],
                            "second": [
                                {"op": "read", "var": alt_src, "into": "va"},
                                {"op": "if", "cond": ["<", "$va", amt], "then": [{"op": "retry"}]},
                                {"op": "read", "var": dst, "into": "vd"},
                                {"op": "write", "var": alt_src, "val": ["-", "$va", amt]},
                                {"op": "write", "var": dst, "val": ["+", "$vd", amt]},
                            ],
                        }
                    ]
                else:
                    ops = [
                        {"op": "read", "var": "a0", "into": "v0"},
                        {"op": "read", "var": "a1", "into": "v1"},
                        {"op": "read", "var": "a2", "into": "v2"},
                        {"op": "read", "var": "a3", "into": "v3"},
                        {
                            "op": "assert",
                            "cond": ["==", ["+", "$v0", "$v1", "$v2", "$v3"], init_total],
                            "msg": "conservation broken",
                        },
                        {"op": "emit", "event": "audit_ok"},
                    ]

                txs.append({
                    "id": f"tx_{i:02d}",
                    "submit_at": submit_at,
                    "cancel_at": cancel_at,
                    "deadline": deadline,
                    "priority": priority,
                    "ops": ops,
                })

            workload = {
                "vars": init_vars,
                "config": {
                    "max_ticks": 600,
                    "quantum": rng.choice([1, 2, 3, 7]),
                    "starvation_threshold": rng.choice([1, 2, 3, 5]),
                },
                "transactions": txs,
            }
            res1 = engine.run(workload)
            res2 = engine.run(workload)
            self.assertEqual(json.dumps(res1, sort_keys=True), json.dumps(res2, sort_keys=True))
            snapshots = assert_invariants_and_opacity(self, workload, res1)
            for svars, _, _ in snapshots:
                self.assertEqual(sum(svars.values()), init_total)
            for tx_id, tx in res1["transactions"].items():
                if tx["status"] == "aborted":
                    self.assertNotEqual(tx["abort_reason"], "conservation broken")


if __name__ == "__main__":
    unittest.main()
