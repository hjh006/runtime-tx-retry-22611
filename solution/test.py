from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine  # noqa: E402


def _noops(n: int):
    return [{"op": "noop"} for _ in range(n)]


class TestExpertSTM(unittest.TestCase):
    def test_01_read_your_own_writes_and_atomicity(self) -> None:
        w = {
            "vars": {"a": 10, "b": 20},
            "transactions": [{
                "id": "t1", "submit_at": 0,
                "ops": [
                    {"op": "read", "var": "a", "into": "a0"},
                    {"op": "write", "var": "a", "val": ["+", "$a0", 5]},
                    {"op": "read", "var": "a", "into": "a1"},
                    {"op": "write", "var": "b", "val": ["*", "$a1", 2]},
                ],
            }],
        }
        res = engine.run(w)
        self.assertEqual(res["vars"], {"a": 15, "b": 30})
        self.assertEqual(res["versions"], {"a": 1, "b": 1})
        sources = [o["source"] for o in res["transactions"]["t1"]["observations"]]
        self.assertEqual(sources, ["tvar", "write_set"])

    def test_02_concurrent_lost_update_prevented(self) -> None:
        w = {
            "vars": {"c": 0},
            "transactions": [
                {
                    "id": f"inc_{i}", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "c", "into": "v"},
                        {"op": "write", "var": "c", "val": ["+", "$v", 1]},
                    ],
                }
                for i in range(5)
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["vars"]["c"], 5)
        self.assertEqual(res["versions"]["c"], 5)
        self.assertEqual(res["stats"]["committed"], 5)

    def test_03_write_skew_prevented(self) -> None:
        w = {
            "vars": {"a": 100, "b": 100},
            "transactions": [
                {
                    "id": "t_a", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "if", "cond": [">=", ["+", "$va", "$vb"], 200], "then": [{"op": "write", "var": "a", "val": ["-", "$va", 100]}]},
                    ],
                },
                {
                    "id": "t_b", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "if", "cond": [">=", ["+", "$va", "$vb"], 200], "then": [{"op": "write", "var": "b", "val": ["-", "$vb", 100]}]},
                    ],
                },
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["vars"]["a"] + res["vars"]["b"], 100)
        self.assertGreaterEqual(res["vars"]["a"], 0)
        self.assertGreaterEqual(res["vars"]["b"], 0)

    def test_04_strict_opacity_transfer_invariant(self) -> None:
        w = {
            "vars": {"a": 60, "b": 40},
            "transactions": [
                {
                    "id": "reader", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        *_noops(5),
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "assert", "cond": ["==", ["+", "$va", "$vb"], 100], "msg": "opacity broken"},
                    ],
                },
                {
                    "id": "xfer", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "write", "var": "a", "val": ["-", "$va", 35]},
                        {"op": "write", "var": "b", "val": ["+", "$vb", 35]},
                    ],
                },
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["transactions"]["reader"]["status"], "committed")
        self.assertGreaterEqual(res["transactions"]["reader"]["conflict_retries"], 1)
        self.assertEqual(res["vars"], {"a": 25, "b": 75})

    def test_05_opacity_catches_aba_version_change(self) -> None:
        w = {
            "vars": {"a": 10, "b": 10, "out": []},
            "transactions": [
                {
                    "id": "r", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        *_noops(9),
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "write", "var": "out", "val": ["list", "$va", "$vb"]},
                    ],
                },
                {"id": "w1", "submit_at": 0, "ops": [{"op": "write", "var": "a", "val": 20}, {"op": "write", "var": "b", "val": 0}]},
                {"id": "w2", "submit_at": 6, "ops": [{"op": "write", "var": "a", "val": 10}]},
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["vars"]["out"], [10, 0])
        self.assertGreaterEqual(res["transactions"]["r"]["conflict_retries"], 1)

    def test_06_abort_and_assert_zero_side_effect_leak(self) -> None:
        w = {
            "vars": {"x": 1, "y": 2},
            "transactions": [
                {
                    "id": "ab1", "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "x", "val": 99},
                        {"op": "emit", "event": "bad1", "data": {}},
                        {"op": "abort", "reason": "nope"},
                    ],
                },
                {
                    "id": "ab2", "submit_at": 5,
                    "ops": [
                        {"op": "write", "var": "y", "val": 88},
                        {"op": "emit", "event": "bad2", "data": {}},
                        {"op": "assert", "cond": False, "msg": "fail"},
                    ],
                },
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["vars"], {"x": 1, "y": 2})
        self.assertEqual(res["versions"], {"x": 0, "y": 0})
        self.assertEqual(res["events"], [])
        self.assertEqual(res["transactions"]["ab1"]["status"], "aborted")
        self.assertEqual(res["transactions"]["ab2"]["status"], "aborted")

    def test_07_conflict_retry_flushes_emits_once(self) -> None:
        w = {
            "vars": {"k": 0},
            "transactions": [
                {
                    "id": "t1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "k", "into": "v"},
                        {"op": "emit", "event": "e1", "data": {"v": "$v"}},
                        {"op": "write", "var": "k", "val": ["+", "$v", 1]},
                    ],
                },
                {
                    "id": "t2", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "k", "into": "v"},
                        {"op": "emit", "event": "e2", "data": {"v": "$v"}},
                        {"op": "write", "var": "k", "val": ["+", "$v", 1]},
                    ],
                },
            ],
        }
        res = engine.run(w)
        self.assertEqual(len(res["events"]), 2)
        self.assertEqual(sorted(e["event"] for e in res["events"]), ["e1", "e2"])

    def test_08_anti_starvation_long_tx_under_writer_storm(self) -> None:
        txs = [{
            "id": "long_tx", "submit_at": 0, "deadline": 80,
            "ops": [
                {"op": "read", "var": "v0", "into": "a"},
                {"op": "noop"},
                {"op": "read", "var": "v1", "into": "b"},
                {"op": "noop"},
                {"op": "read", "var": "v2", "into": "c"},
                {"op": "noop"},
                {"op": "write", "var": "v0", "val": ["+", "$a", 50]},
                {"op": "write", "var": "out", "val": ["+", "$a", "$b", "$c"]},
            ],
        }]
        for i in range(10):
            txs.append({
                "id": f"w{i}", "submit_at": i * 3,
                "ops": [
                    {"op": "read", "var": "v0", "into": "x"},
                    {"op": "write", "var": "v0", "val": ["+", "$x", 1]},
                ],
            })
        res = engine.run({
            "vars": {"v0": 0, "v1": 2, "v2": 3, "out": 0},
            "config": {"max_ticks": 250, "quantum": 1, "starvation_threshold": 3},
            "transactions": txs,
        })
        self.assertEqual(res["transactions"]["long_tx"]["status"], "committed")
        self.assertLessEqual(res["transactions"]["long_tx"]["conflict_retries"], 4)
        self.assertEqual(res["vars"]["v0"], 60)

    def test_09_blocking_retry_parks_and_wakes(self) -> None:
        w = {
            "vars": {"flag": 0, "out": 0},
            "transactions": [
                {
                    "id": "waiter", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "flag", "into": "f"},
                        {"op": "if", "cond": ["==", "$f", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "out", "val": "$f"},
                    ],
                },
                {"id": "setter", "submit_at": 8, "ops": [{"op": "write", "var": "flag", "val": 7}]},
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["vars"], {"flag": 7, "out": 7})
        self.assertGreaterEqual(res["transactions"]["waiter"]["parks"], 1)
        self.assertEqual(res["watchlists"], {"flag": [], "out": []})

    def test_10_stale_retry_prevents_lost_wakeup(self) -> None:
        w = {
            "vars": {"x": 0, "y": 0},
            "transactions": [
                {
                    "id": "waiter", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "x", "into": "vx"},
                        *_noops(4),
                        {"op": "if", "cond": ["==", "$vx", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "y", "val": "$vx"},
                    ],
                },
                {
                    "id": "writer", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "x", "into": "vx"},
                        {"op": "write", "var": "x", "val": 99},
                    ],
                },
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["transactions"]["waiter"]["status"], "committed")
        self.assertGreaterEqual(res["transactions"]["waiter"]["stale_retries"], 1)
        self.assertEqual(res["vars"], {"x": 99, "y": 99})

    def test_11_or_else_rollback_and_outer_state_preserved(self) -> None:
        w = {
            "vars": {"outer": 0, "dirty": 0, "c1": 0, "out": 0},
            "transactions": [{
                "id": "t1", "submit_at": 0,
                "ops": [
                    {"op": "write", "var": "outer", "val": 5},
                    {"op": "emit", "event": "keep", "data": {}},
                    {
                        "op": "or_else",
                        "first": [
                            {"op": "write", "var": "outer", "val": 555},
                            {"op": "write", "var": "dirty", "val": 1},
                            {"op": "emit", "event": "drop", "data": {}},
                            {"op": "read", "var": "c1", "into": "v"},
                            {"op": "if", "cond": ["==", "$v", 0], "then": [{"op": "retry"}]},
                        ],
                        "second": [
                            {"op": "read", "var": "outer", "into": "vo"},
                            {"op": "write", "var": "out", "val": "$vo"},
                        ],
                    },
                ],
            }],
        }
        res = engine.run(w)
        self.assertEqual(res["vars"], {"outer": 5, "dirty": 0, "c1": 0, "out": 5})
        self.assertEqual([e["event"] for e in res["events"]], ["keep"])

    def test_12_or_else_union_watchlist_wake_from_first(self) -> None:
        w = {
            "vars": {"c1": 0, "c2": 0, "out": 0},
            "transactions": [
                {
                    "id": "cons", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [
                            {"op": "read", "var": "c1", "into": "v"},
                            {"op": "if", "cond": ["==", "$v", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v"},
                        ],
                        "second": [
                            {"op": "read", "var": "c2", "into": "v"},
                            {"op": "if", "cond": ["==", "$v", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v"},
                        ],
                    }],
                },
                {"id": "p1", "submit_at": 15, "ops": [{"op": "write", "var": "c1", "val": 33}]},
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["transactions"]["cons"]["status"], "committed")
        self.assertEqual(res["vars"]["out"], 33)
        self.assertEqual(res["watchlists"], {"c1": [], "c2": [], "out": []})

    def test_13_nested_or_else_union_wait(self) -> None:
        w = {
            "vars": {"c1": 0, "c2": 0, "c3": 0, "out": 0},
            "transactions": [
                {
                    "id": "cons", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [{
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": "c1", "into": "v"},
                                {"op": "if", "cond": ["==", "$v", 0], "then": [{"op": "retry"}]},
                                {"op": "write", "var": "out", "val": "$v"},
                            ],
                            "second": [
                                {"op": "read", "var": "c2", "into": "v"},
                                {"op": "if", "cond": ["==", "$v", 0], "then": [{"op": "retry"}]},
                                {"op": "write", "var": "out", "val": "$v"},
                            ],
                        }],
                        "second": [
                            {"op": "read", "var": "c3", "into": "v"},
                            {"op": "if", "cond": ["==", "$v", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v"},
                        ],
                    }],
                },
                {"id": "p2", "submit_at": 20, "ops": [{"op": "write", "var": "c2", "val": 44}]},
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["vars"]["out"], 44)
        self.assertEqual(res["stats"]["active_watchers_at_end"], 0)

    def test_14_or_else_abort_propagates_without_fallback(self) -> None:
        w = {
            "vars": {"out": 0},
            "transactions": [{
                "id": "t_ab", "submit_at": 0,
                "ops": [{
                    "op": "or_else",
                    "first": [{"op": "abort", "reason": "boom"}],
                    "second": [{"op": "write", "var": "out", "val": 1}],
                }],
            }],
        }
        res = engine.run(w)
        self.assertEqual(res["transactions"]["t_ab"]["status"], "aborted")
        self.assertEqual(res["vars"]["out"], 0)

    def test_15_cancel_parked_multi_tvar_waiter_zero_dangling(self) -> None:
        w = {
            "vars": {"a": 0, "b": 0, "c": 0},
            "transactions": [
                {
                    "id": "w_cancel", "submit_at": 0, "cancel_at": 10,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "read", "var": "c", "into": "vc"},
                        {"op": "if", "cond": ["==", ["+", "$va", "$vb", "$vc"], 0], "then": [{"op": "retry"}]},
                    ],
                },
                {
                    "id": "writer", "submit_at": 15,
                    "ops": [{"op": "write", "var": "a", "val": 1}, {"op": "write", "var": "b", "val": 1}],
                },
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["transactions"]["w_cancel"]["status"], "cancelled")
        self.assertEqual(res["stats"]["dangling_watchers"], [])
        self.assertEqual(res["stats"]["ghost_wakeups"], 0)
        self.assertEqual(res["watchlists"], {"a": [], "b": [], "c": []})

    def test_16_cancel_preserves_other_shared_waiters(self) -> None:
        w = {
            "vars": {"sig": 0, "ok1": 0, "ok2": 0},
            "transactions": [
                {
                    "id": "w1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "sig", "into": "s"},
                        {"op": "if", "cond": ["==", "$s", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "ok1", "val": "$s"},
                    ],
                },
                {
                    "id": "w2", "submit_at": 0, "cancel_at": 10,
                    "ops": [
                        {"op": "read", "var": "sig", "into": "s"},
                        {"op": "if", "cond": ["==", "$s", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "ok2", "val": "$s"},
                    ],
                },
                {"id": "go", "submit_at": 15, "ops": [{"op": "write", "var": "sig", "val": 5}]},
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["transactions"]["w1"]["status"], "committed")
        self.assertEqual(res["transactions"]["w2"]["status"], "cancelled")
        self.assertEqual(res["vars"], {"sig": 5, "ok1": 5, "ok2": 0})
        self.assertEqual(res["stats"]["ghost_wakeups"], 0)

    def test_17_escalated_tx_releases_reservation_on_retry_and_cancel(self) -> None:
        w = {
            "vars": {"v0": 0, "gate": 0, "done": 0},
            "config": {"max_ticks": 150, "quantum": 1, "starvation_threshold": 2},
            "transactions": [
                {
                    "id": "esc", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "v0", "into": "x"},
                        *_noops(4),
                        {"op": "read", "var": "v0", "into": "x2"},
                        {"op": "read", "var": "gate", "into": "g"},
                        {"op": "if", "cond": ["==", "$g", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "done", "val": "$x2"},
                    ],
                },
                {"id": "w1", "submit_at": 0, "ops": [{"op": "read", "var": "v0", "into": "x"}, {"op": "write", "var": "v0", "val": ["+", "$x", 1]}]},
                {"id": "w2", "submit_at": 11, "ops": [{"op": "read", "var": "v0", "into": "x"}, {"op": "write", "var": "v0", "val": ["+", "$x", 1]}]},
                {"id": "opener", "submit_at": 20, "ops": [{"op": "write", "var": "gate", "val": 1}]},
            ],
        }
        res = engine.run(w)
        self.assertEqual(res["transactions"]["esc"]["status"], "committed")
        self.assertEqual(res["vars"]["done"], 2)
        self.assertGreaterEqual(res["transactions"]["esc"]["conflict_retries"], 2)

    def test_18_determinism_and_cli(self) -> None:
        sample = HERE.parent / "starter" / "sample.json"
        p1 = subprocess.run([sys.executable, str(HERE / "engine.py"), str(sample)], capture_output=True, text=True, check=True)
        p2 = subprocess.run([sys.executable, str(HERE / "engine.py"), str(sample)], capture_output=True, text=True, check=True)
        self.assertEqual(p1.stdout, p2.stdout)
        parsed = json.loads(p1.stdout)
        self.assertEqual(parsed["vars"], {"alice": 75, "bob": 75})


if __name__ == "__main__":
    unittest.main()
