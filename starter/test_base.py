from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine  # noqa: E402


class TestBaseSTM(unittest.TestCase):
    def test_01_single_read_write_arithmetic(self) -> None:
        workload = {
            "vars": {"x": 10, "y": 25, "sum": 0},
            "transactions": [
                {
                    "id": "t1",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "x", "into": "vx"},
                        {"op": "read", "var": "y", "into": "vy"},
                        {"op": "set", "into": "s", "val": ["+", "$vx", "$vy"]},
                        {"op": "write", "var": "sum", "val": "$s"},
                    ],
                }
            ],
        }
        res = engine.run(workload)
        self.assertEqual(res["vars"], {"x": 10, "y": 25, "sum": 35})
        self.assertEqual(res["versions"], {"x": 0, "y": 0, "sum": 1})
        self.assertEqual(res["transactions"]["t1"]["status"], "committed")
        self.assertEqual(res["transactions"]["t1"]["commit_seq"], 1)

    def test_02_sequential_non_overlapping_transfers(self) -> None:
        workload = {
            "vars": {"a": 100, "b": 100},
            "transactions": [
                {
                    "id": "t1",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "write", "var": "a", "val": ["-", "$va", 30]},
                        {"op": "write", "var": "b", "val": ["+", "$vb", 30]},
                    ],
                },
                {
                    "id": "t2",
                    "submit_at": 20,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "write", "var": "a", "val": ["+", "$va", 15]},
                        {"op": "write", "var": "b", "val": ["-", "$vb", 15]},
                    ],
                },
            ],
        }
        res = engine.run(workload)
        self.assertEqual(res["vars"], {"a": 85, "b": 115})
        self.assertEqual(res["versions"], {"a": 2, "b": 2})
        self.assertEqual(res["stats"]["committed"], 2)
        self.assertEqual([c["tx_id"] for c in res["commits"]], ["t1", "t2"])

    def test_03_conditional_and_list_queue_ops(self) -> None:
        workload = {
            "vars": {"q": ["alpha"], "popped": None, "size": 0},
            "transactions": [
                {
                    "id": "t_queue",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "q", "into": "vq"},
                        {"op": "write", "var": "q", "val": ["append", "$vq", "beta"]},
                        {"op": "read", "var": "q", "into": "vq2"},
                        {
                            "op": "if",
                            "cond": [">", ["len", "$vq2"], 0],
                            "then": [
                                {"op": "set", "into": "item", "val": ["head", "$vq2"]},
                                {"op": "write", "var": "q", "val": ["tail", "$vq2"]},
                                {"op": "write", "var": "popped", "val": "$item"},
                                {"op": "write", "var": "size", "val": ["len", ["tail", "$vq2"]]},
                            ],
                        },
                    ],
                }
            ],
        }
        res = engine.run(workload)
        self.assertEqual(res["vars"]["q"], ["beta"])
        self.assertEqual(res["vars"]["popped"], "alpha")
        self.assertEqual(res["vars"]["size"], 1)
        self.assertEqual(res["versions"]["q"], 1)

    def test_04_read_only_preserves_versions(self) -> None:
        workload = {
            "vars": {"k": 42, "m": 7},
            "transactions": [
                {
                    "id": "ro",
                    "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "k", "into": "vk"},
                        {"op": "read", "var": "m", "into": "vm"},
                        {"op": "assert", "cond": ["==", ["+", "$vk", "$vm"], 49], "msg": "sum mismatch"},
                        {"op": "emit", "event": "checked", "data": {"total": ["+", "$vk", "$vm"]}},
                    ],
                }
            ],
        }
        res = engine.run(workload)
        self.assertEqual(res["transactions"]["ro"]["status"], "committed")
        self.assertEqual(res["versions"], {"k": 0, "m": 0})
        self.assertEqual(len(res["events"]), 1)
        self.assertEqual(res["events"][0]["event"], "checked")
        self.assertEqual(res["events"][0]["data"], {"total": 49})
        self.assertEqual(res["events"][0]["commit_seq"], 1)

    def test_05_or_else_first_branch_succeeds(self) -> None:
        workload = {
            "vars": {"ch1": 11, "ch2": 22, "out": 0},
            "transactions": [
                {
                    "id": "t_or",
                    "submit_at": 0,
                    "ops": [
                        {
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": "ch1", "into": "v1"},
                                {"op": "write", "var": "out", "val": "$v1"},
                            ],
                            "second": [
                                {"op": "read", "var": "ch2", "into": "v2"},
                                {"op": "write", "var": "out", "val": "$v2"},
                            ],
                        }
                    ],
                }
            ],
        }
        res = engine.run(workload)
        self.assertEqual(res["vars"]["out"], 11)
        self.assertEqual(res["transactions"]["t_or"]["status"], "committed")

    def test_06_read_your_own_writes_single_tx(self) -> None:
        workload = {
            "vars": {"x": 5, "y": 0},
            "transactions": [
                {
                    "id": "t_ryow",
                    "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "x", "val": 12},
                        {"op": "read", "var": "x", "into": "vx"},
                        {"op": "write", "var": "y", "val": ["*", "$vx", 3]},
                    ],
                }
            ],
        }
        res = engine.run(workload)
        self.assertEqual(res["vars"], {"x": 12, "y": 36})
        self.assertEqual(res["versions"], {"x": 1, "y": 1})
        self.assertEqual(res["transactions"]["t_ryow"]["status"], "committed")

    def test_07_cli_sample_json(self) -> None:
        sample = HERE / "sample.json"
        if not sample.exists():
            sample = Path(__file__).resolve().parent / "sample.json"
        proc = subprocess.run(
            [sys.executable, str(HERE / "engine.py"), str(sample)],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["vars"], {"alice": 75, "bob": 75})
        self.assertEqual(data["stats"]["committed"], 1)
        self.assertEqual(data["events"][0]["event"], "transfer")


if __name__ == "__main__":
    unittest.main()
