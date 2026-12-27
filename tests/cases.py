from __future__ import annotations

from typing import Any, Dict, List


def _noops(n: int) -> List[Dict[str, Any]]:
    return [{"op": "noop"} for _ in range(n)]


def get_cases() -> List[Dict[str, Any]]:
    """Return the 40 deterministic STM benchmark scenarios:
    - 6 legacy (single/sequential baseline compatibility)
    - 16 core (isolation, write-skew, opacity, rollback, anti-starvation,
               blocking retry, stale retry, or_else, waiter cancellation)
    - 18 edge (nested or_else, outer checkpoint preservation, exception
               propagation, ABA opacity, RYOW conflict, snapshot extension,
               reservation release on retry/cancel, multi-channel pipeline)
    """
    cases: List[Dict[str, Any]] = []

    # =========================================================================
    # LEGACY (6 cases)
    # =========================================================================
    cases.append({
        "id": "legacy_01_single_read_write",
        "category": "legacy",
        "description": "Single uncontended transaction reads two TVars and writes their sum.",
        "workload": {
            "vars": {"x": 14, "y": 28, "z": 0},
            "transactions": [{
                "id": "t1", "submit_at": 0,
                "ops": [
                    {"op": "read", "var": "x", "into": "vx"},
                    {"op": "read", "var": "y", "into": "vy"},
                    {"op": "write", "var": "z", "val": ["+", "$vx", "$vy"]},
                ],
            }],
        },
        "expect": {
            "must_commit": ["t1"],
            "expected_vars": {"x": 14, "y": 28, "z": 42},
            "expected_versions": {"x": 0, "y": 0, "z": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "legacy_02_sequential_transfers",
        "category": "legacy",
        "description": "Three non-overlapping sequential transfers preserve total funds.",
        "workload": {
            "vars": {"a": 100, "b": 100, "c": 100},
            "transactions": [
                {
                    "id": "t1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "write", "var": "a", "val": ["-", "$va", 25]},
                        {"op": "write", "var": "b", "val": ["+", "$vb", 25]},
                    ],
                },
                {
                    "id": "t2", "submit_at": 20,
                    "ops": [
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "read", "var": "c", "into": "vc"},
                        {"op": "write", "var": "b", "val": ["-", "$vb", 40]},
                        {"op": "write", "var": "c", "val": ["+", "$vc", 40]},
                    ],
                },
                {
                    "id": "t3", "submit_at": 40,
                    "ops": [
                        {"op": "read", "var": "c", "into": "vc"},
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "write", "var": "c", "val": ["-", "$vc", 15]},
                        {"op": "write", "var": "a", "val": ["+", "$va", 15]},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["t1", "t2", "t3"],
            "expected_vars": {"a": 90, "b": 85, "c": 125},
            "invariants": [{"kind": "sum_eq", "vars": ["a", "b", "c"], "value": 300}],
            "commit_order": [("t1", "t2"), ("t2", "t3")],
        },
    })

    cases.append({
        "id": "legacy_03_branch_and_list_queue",
        "category": "legacy",
        "description": "Conditional branching and immutable list queue helpers in one transaction.",
        "workload": {
            "vars": {"q": ["j1"], "out": None},
            "transactions": [{
                "id": "t_q", "submit_at": 0,
                "ops": [
                    {"op": "read", "var": "q", "into": "vq"},
                    {"op": "write", "var": "q", "val": ["append", "$vq", "j2"]},
                    {"op": "read", "var": "q", "into": "vq2"},
                    {
                        "op": "if",
                        "cond": ["==", ["len", "$vq2"], 2],
                        "then": [
                            {"op": "write", "var": "out", "val": ["head", "$vq2"]},
                            {"op": "write", "var": "q", "val": ["tail", "$vq2"]},
                        ],
                        "else": [{"op": "write", "var": "out", "val": "wrong"}],
                    },
                ],
            }],
        },
        "expect": {
            "must_commit": ["t_q"],
            "expected_vars": {"q": ["j2"], "out": "j1"},
            "expected_versions": {"q": 1, "out": 1},
        },
    })

    cases.append({
        "id": "legacy_04_read_only_no_version_bump",
        "category": "legacy",
        "description": "Read-only transaction emits summary without bumping any TVar version.",
        "workload": {
            "vars": {"p": 11, "q": 31},
            "transactions": [{
                "id": "t_ro", "submit_at": 0,
                "ops": [
                    {"op": "read", "var": "p", "into": "vp"},
                    {"op": "read", "var": "q", "into": "vq"},
                    {"op": "emit", "event": "audit", "data": {"sum": ["+", "$vp", "$vq"]}},
                ],
            }],
        },
        "expect": {
            "must_commit": ["t_ro"],
            "expected_versions": {"p": 0, "q": 0},
            "expected_events": [("t_ro", "audit")],
        },
    })

    cases.append({
        "id": "legacy_05_or_else_first_succeeds",
        "category": "legacy",
        "description": "Single transaction or_else commits first branch and skips second.",
        "workload": {
            "vars": {"c1": 7, "c2": 9, "dst": 0},
            "transactions": [{
                "id": "t_oe", "submit_at": 0,
                "ops": [{
                    "op": "or_else",
                    "first": [
                        {"op": "read", "var": "c1", "into": "v"},
                        {"op": "write", "var": "dst", "val": "$v"},
                        {"op": "emit", "event": "took_first", "data": {}},
                    ],
                    "second": [
                        {"op": "read", "var": "c2", "into": "v"},
                        {"op": "write", "var": "dst", "val": "$v"},
                        {"op": "emit", "event": "took_second", "data": {}},
                    ],
                }],
            }],
        },
        "expect": {
            "must_commit": ["t_oe"],
            "expected_vars": {"dst": 7},
            "expected_events": [("t_oe", "took_first")],
            "forbidden_events": ["took_second"],
        },
    })

    cases.append({
        "id": "legacy_06_ryow_single_tx",
        "category": "legacy",
        "description": "Single transaction sees its own buffered write on subsequent read.",
        "workload": {
            "vars": {"x": 3, "y": 0},
            "transactions": [{
                "id": "t_ryow", "submit_at": 0,
                "ops": [
                    {"op": "write", "var": "x", "val": 10},
                    {"op": "read", "var": "x", "into": "vx"},
                    {"op": "write", "var": "x", "val": ["+", "$vx", 5]},
                    {"op": "read", "var": "x", "into": "vx2"},
                    {"op": "write", "var": "y", "val": ["*", "$vx2", 2]},
                ],
            }],
        },
        "expect": {
            "must_commit": ["t_ryow"],
            "expected_vars": {"x": 15, "y": 30},
            "expected_versions": {"x": 1, "y": 1},
        },
    })

    # =========================================================================
    # CORE (16 cases)
    # =========================================================================
    cases.append({
        "id": "core_01_lost_update_prevention",
        "category": "core",
        "description": "Two concurrent increments on the same counter must both serialize cleanly.",
        "workload": {
            "vars": {"counter": 0},
            "transactions": [
                {
                    "id": "inc1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "counter", "into": "c"},
                        {"op": "write", "var": "counter", "val": ["+", "$c", 1]},
                    ],
                },
                {
                    "id": "inc2", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "counter", "into": "c"},
                        {"op": "write", "var": "counter", "val": ["+", "$c", 1]},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["inc1", "inc2"],
            "expected_vars": {"counter": 2},
            "expected_versions": {"counter": 2},
        },
    })

    cases.append({
        "id": "core_02_write_skew_prevention",
        "category": "core",
        "description": "Classic bank write-skew: both txs check a+b>=200 and withdraw 100 from disjoint accounts.",
        "workload": {
            "vars": {"a": 100, "b": 100},
            "transactions": [
                {
                    "id": "w_a", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {
                            "op": "if",
                            "cond": [">=", ["+", "$va", "$vb"], 200],
                            "then": [{"op": "write", "var": "a", "val": ["-", "$va", 100]}],
                        },
                    ],
                },
                {
                    "id": "w_b", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {
                            "op": "if",
                            "cond": [">=", ["+", "$va", "$vb"], 200],
                            "then": [{"op": "write", "var": "b", "val": ["-", "$vb", 100]}],
                        },
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["w_a", "w_b"],
            "invariants": [
                {"kind": "non_negative", "vars": ["a", "b"]},
                {"kind": "sum_eq", "vars": ["a", "b"], "value": 100},
            ],
        },
    })

    cases.append({
        "id": "core_03_three_way_write_skew_cycle",
        "category": "core",
        "description": "Three-way cyclic write-skew across doctors on-call invariant (a+b+c >= 1).",
        "workload": {
            "vars": {"d1": 1, "d2": 1, "d3": 1},
            "transactions": [
                {
                    "id": "off1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "d1", "into": "x1"},
                        {"op": "read", "var": "d2", "into": "x2"},
                        {"op": "read", "var": "d3", "into": "x3"},
                        {
                            "op": "if",
                            "cond": [">=", ["+", "$x1", "$x2", "$x3"], 2],
                            "then": [{"op": "write", "var": "d1", "val": 0}],
                        },
                    ],
                },
                {
                    "id": "off2", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "d2", "into": "x2"},
                        {"op": "read", "var": "d3", "into": "x3"},
                        {"op": "read", "var": "d1", "into": "x1"},
                        {
                            "op": "if",
                            "cond": [">=", ["+", "$x1", "$x2", "$x3"], 2],
                            "then": [{"op": "write", "var": "d2", "val": 0}],
                        },
                    ],
                },
                {
                    "id": "off3", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "d3", "into": "x3"},
                        {"op": "read", "var": "d1", "into": "x1"},
                        {"op": "read", "var": "d2", "into": "x2"},
                        {
                            "op": "if",
                            "cond": [">=", ["+", "$x1", "$x2", "$x3"], 2],
                            "then": [{"op": "write", "var": "d3", "val": 0}],
                        },
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["off1", "off2", "off3"],
            "invariants": [
                {"kind": "non_negative", "vars": ["d1", "d2", "d3"]},
                {"kind": "sum_eq", "vars": ["d1", "d2", "d3"], "value": 1},
            ],
        },
    })

    cases.append({
        "id": "core_04_opacity_transfer_invariant",
        "category": "core",
        "description": "Strict opacity prevents doomed reader from ever observing a+b!=100 mid-attempt.",
        "workload": {
            "vars": {"a": 50, "b": 50},
            "transactions": [
                {
                    "id": "t_reader", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        *_noops(5),
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "assert", "cond": ["==", ["+", "$va", "$vb"], 100], "msg": "torn read"},
                        {"op": "emit", "event": "sum_ok", "data": {"sum": ["+", "$va", "$vb"]}},
                    ],
                },
                {
                    "id": "t_xfer", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "xa"},
                        {"op": "read", "var": "b", "into": "xb"},
                        {"op": "write", "var": "a", "val": ["-", "$xa", 40]},
                        {"op": "write", "var": "b", "val": ["+", "$xb", 40]},
                        {"op": "emit", "event": "xfer", "data": {}},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["t_reader", "t_xfer"],
            "expected_vars": {"a": 10, "b": 90},
            "min_conflict_retries": {"t_reader": 1},
            "expected_event_multiset": [("t_xfer", "xfer"), ("t_reader", "sum_ok")],
        },
    })

    cases.append({
        "id": "core_05_opacity_multi_step_division_guard",
        "category": "core",
        "description": "Strict opacity prevents division-by-zero assert crash in doomed attempt.",
        "workload": {
            "vars": {"valid": 1, "denom": 5, "res": 0},
            "transactions": [
                {
                    "id": "t_div", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "valid", "into": "v"},
                        *_noops(5),
                        {"op": "read", "var": "denom", "into": "d"},
                        {
                            "op": "if",
                            "cond": ["==", "$v", 1],
                            "then": [
                                {"op": "assert", "cond": ["!=", "$d", 0], "msg": "div by zero opacity bug"},
                                {"op": "write", "var": "res", "val": ["//", 100, "$d"]},
                            ],
                        },
                    ],
                },
                {
                    "id": "t_close", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "valid", "into": "v"},
                        {"op": "read", "var": "denom", "into": "d"},
                        {"op": "write", "var": "valid", "val": 0},
                        {"op": "write", "var": "denom", "val": 0},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["t_div", "t_close"],
            "expected_vars": {"valid": 0, "denom": 0, "res": 0},
            "min_conflict_retries": {"t_div": 1},
        },
    })

    cases.append({
        "id": "core_06_abort_zero_leak_writes_and_emits",
        "category": "core",
        "description": "Explicit abort rolls back all tentative writes and buffered emits with zero leakage.",
        "workload": {
            "vars": {"a": 10, "b": 20, "c": 30, "seen_a": -1},
            "transactions": [
                {
                    "id": "t_ab", "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "a", "val": 999},
                        {"op": "write", "var": "b", "val": 888},
                        {"op": "emit", "event": "leaked_ev", "data": {"x": 1}},
                        {"op": "noop"},
                        {"op": "write", "var": "c", "val": 777},
                        {"op": "emit", "event": "leaked_ev2", "data": {"x": 2}},
                        {"op": "abort", "reason": "user_rollback"},
                    ],
                },
                {
                    "id": "t_obs", "submit_at": 0,
                    "ops": [
                        {"op": "noop"},
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "write", "var": "seen_a", "val": "$va"},
                        {"op": "emit", "event": "clean_obs", "data": {"a": "$va"}},
                    ],
                },
            ],
        },
        "expect": {
            "must_status": {"t_ab": "aborted", "t_obs": "committed"},
            "expected_vars": {"a": 10, "b": 20, "c": 30, "seen_a": 10},
            "expected_versions": {"a": 0, "b": 0, "c": 0, "seen_a": 1},
            "expected_events": [("t_obs", "clean_obs")],
            "forbidden_events": ["leaked_ev", "leaked_ev2"],
        },
    })

    cases.append({
        "id": "core_07_assert_failure_rollback_isolation",
        "category": "core",
        "description": "Failed assertion rolls back mutations while concurrent sibling commits cleanly.",
        "workload": {
            "vars": {"bal": 50, "audit": 0},
            "transactions": [
                {
                    "id": "t_bad", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "bal", "into": "b"},
                        {"op": "write", "var": "bal", "val": ["-", "$b", 100]},
                        {"op": "emit", "event": "bad_withdraw", "data": {}},
                        {"op": "assert", "cond": [">=", "$b", 100], "msg": "overdraft"},
                    ],
                },
                {
                    "id": "t_good", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "bal", "into": "b"},
                        {"op": "write", "var": "bal", "val": ["+", "$b", 25]},
                        {"op": "write", "var": "audit", "val": 1},
                        {"op": "emit", "event": "deposit_ok", "data": {}},
                    ],
                },
            ],
        },
        "expect": {
            "must_status": {"t_bad": "aborted", "t_good": "committed"},
            "expected_vars": {"bal": 75, "audit": 1},
            "expected_events": [("t_good", "deposit_ok")],
            "forbidden_events": ["bad_withdraw"],
        },
    })

    cases.append({
        "id": "core_08_conflict_retry_no_duplicate_emits",
        "category": "core",
        "description": "Conflicting transactions that emit before committing must emit exactly once each.",
        "workload": {
            "vars": {"k": 0},
            "transactions": [
                {
                    "id": "tx1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "k", "into": "v"},
                        {"op": "emit", "event": "tx1_done", "data": {"prev": "$v"}},
                        {"op": "write", "var": "k", "val": ["+", "$v", 10]},
                    ],
                },
                {
                    "id": "tx2", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "k", "into": "v"},
                        {"op": "emit", "event": "tx2_done", "data": {"prev": "$v"}},
                        {"op": "write", "var": "k", "val": ["+", "$v", 20]},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["tx1", "tx2"],
            "expected_vars": {"k": 30},
            "expected_event_multiset": [("tx1", "tx1_done"), ("tx2", "tx2_done")],
        },
    })

    # Core 09: Heavy contention anti-starvation under writer storm
    storm_txs: List[Dict[str, Any]] = [{
        "id": "t_long",
        "submit_at": 0,
        "deadline": 80,
        "ops": [
            {"op": "read", "var": "v0", "into": "a0"},
            {"op": "noop"},
            {"op": "read", "var": "v1", "into": "a1"},
            {"op": "noop"},
            {"op": "read", "var": "v2", "into": "a2"},
            {"op": "noop"},
            {"op": "read", "var": "v3", "into": "a3"},
            {"op": "noop"},
            {"op": "set", "into": "tot", "val": ["+", "$a0", "$a1", "$a2", "$a3"]},
            {"op": "write", "var": "snap_sum", "val": "$tot"},
            {"op": "write", "var": "v0", "val": ["+", "$a0", 100]},
            {"op": "emit", "event": "long_committed", "data": {"sum": "$tot"}},
        ],
    }]
    for i in range(12):
        storm_txs.append({
            "id": f"w_{i:02d}",
            "submit_at": i * 3,
            "ops": [
                {"op": "read", "var": "v0", "into": "x"},
                {"op": "write", "var": "v0", "val": ["+", "$x", 1]},
            ],
        })
    cases.append({
        "id": "core_09_starvation_long_tx_vs_writer_storm",
        "category": "core",
        "description": "Long multi-TVar tx escalates under 12-writer storm and commits before tight deadline.",
        "workload": {
            "vars": {"v0": 0, "v1": 5, "v2": 10, "v3": 15, "snap_sum": -1},
            "config": {"max_ticks": 300, "quantum": 1, "starvation_threshold": 3},
            "transactions": storm_txs,
        },
        "expect": {
            "must_commit": ["t_long"] + [f"w_{i:02d}" for i in range(12)],
            "expected_vars": {"v0": 112, "v1": 5, "v2": 10, "v3": 15},
            "min_conflict_retries": {"t_long": 1},
            "max_conflict_retries": {"t_long": 5},
            "empty_watchlists": True,
        },
    })

    # Core 10: Symmetric livelock resolution among 4 identical multi-TVar txs
    sym_txs = [
        {
            "id": f"sym_{i}",
            "submit_at": 0,
            "ops": [
                {"op": "read", "var": "x", "into": "vx"},
                {"op": "read", "var": "y", "into": "vy"},
                {"op": "read", "var": "z", "into": "vz"},
                {"op": "write", "var": "x", "val": ["+", "$vx", 1]},
                {"op": "write", "var": "y", "val": ["+", "$vy", 2]},
                {"op": "write", "var": "z", "val": ["+", "$vz", 3]},
            ],
        }
        for i in range(4)
    ]
    cases.append({
        "id": "core_10_symmetric_livelock_resolution",
        "category": "core",
        "description": "Four identical conflicting transactions resolve symmetry with bounded retries.",
        "workload": {
            "vars": {"x": 0, "y": 0, "z": 0},
            "config": {"max_ticks": 250, "quantum": 1, "starvation_threshold": 2},
            "transactions": sym_txs,
        },
        "expect": {
            "must_commit": [f"sym_{i}" for i in range(4)],
            "expected_vars": {"x": 4, "y": 8, "z": 12},
            "max_conflict_retries": {"sym_0": 5, "sym_1": 5, "sym_2": 5, "sym_3": 5},
        },
    })

    cases.append({
        "id": "core_11_blocking_retry_producer_consumer",
        "category": "core",
        "description": "Consumer parks on empty queue via retry(), producer pushes, consumer wakes and pops.",
        "workload": {
            "vars": {"q": [], "consumed": []},
            "transactions": [
                {
                    "id": "consumer", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "q", "into": "vq"},
                        {
                            "op": "if",
                            "cond": ["==", ["len", "$vq"], 0],
                            "then": [{"op": "retry"}],
                        },
                        {"op": "set", "into": "item", "val": ["head", "$vq"]},
                        {"op": "write", "var": "q", "val": ["tail", "$vq"]},
                        {"op": "read", "var": "consumed", "into": "vc"},
                        {"op": "write", "var": "consumed", "val": ["append", "$vc", "$item"]},
                        {"op": "emit", "event": "popped", "data": {"item": "$item"}},
                    ],
                },
                {
                    "id": "producer", "submit_at": 8,
                    "ops": [
                        {"op": "read", "var": "q", "into": "vq"},
                        {"op": "write", "var": "q", "val": ["append", "$vq", "msg_1"]},
                        {"op": "emit", "event": "pushed", "data": {"item": "msg_1"}},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["producer", "consumer"],
            "expected_vars": {"q": [], "consumed": ["msg_1"]},
            "commit_order": [("producer", "consumer")],
            "min_parks": {"consumer": 1},
            "expected_events": [("producer", "pushed"), ("consumer", "popped")],
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "core_12_retry_stale_readset_no_lost_wakeup",
        "category": "core",
        "description": "Calling retry() on an already-stale read-set must retry immediately instead of parking forever.",
        "workload": {
            "vars": {"x": 0, "y": 0},
            "transactions": [
                {
                    "id": "t_waiter", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "x", "into": "vx"},
                        *_noops(4),
                        {"op": "if", "cond": ["==", "$vx", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "y", "val": "$vx"},
                    ],
                },
                {
                    "id": "t_writer", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "x", "into": "vx"},
                        {"op": "write", "var": "x", "val": 42},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["t_writer", "t_waiter"],
            "expected_vars": {"x": 42, "y": 42},
            "min_stale_retries": {"t_waiter": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "core_13_or_else_fallback_rollback_first",
        "category": "core",
        "description": "or_else rolls back first branch tentative writes and emits while keeping first read-set.",
        "workload": {
            "vars": {"ch1": 0, "ch2": 7, "scratch": 0, "out": 0},
            "transactions": [{
                "id": "t_or", "submit_at": 0,
                "ops": [{
                    "op": "or_else",
                    "first": [
                        {"op": "write", "var": "scratch", "val": 999},
                        {"op": "emit", "event": "first_leak", "data": {}},
                        {"op": "read", "var": "ch1", "into": "v1"},
                        {"op": "if", "cond": ["==", "$v1", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "out", "val": "$v1"},
                    ],
                    "second": [
                        {"op": "read", "var": "ch2", "into": "v2"},
                        {"op": "if", "cond": ["==", "$v2", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "out", "val": "$v2"},
                        {"op": "emit", "event": "second_ok", "data": {"v": "$v2"}},
                    ],
                }],
            }],
        },
        "expect": {
            "must_commit": ["t_or"],
            "expected_vars": {"ch1": 0, "ch2": 7, "scratch": 0, "out": 7},
            "expected_events": [("t_or", "second_ok")],
            "forbidden_events": ["first_leak"],
            "required_read_set_keys": {"t_or": ["ch1", "ch2"]},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "core_14_or_else_union_wait_wake_from_first",
        "category": "core",
        "description": "or_else where both branches retry parks on union {ch1, ch2} and wakes on ch1 write.",
        "workload": {
            "vars": {"ch1": 0, "ch2": 0, "out": 0},
            "transactions": [
                {
                    "id": "consumer", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [
                            {"op": "read", "var": "ch1", "into": "v1"},
                            {"op": "if", "cond": ["==", "$v1", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v1"},
                            {"op": "emit", "event": "from_ch1", "data": {}},
                        ],
                        "second": [
                            {"op": "read", "var": "ch2", "into": "v2"},
                            {"op": "if", "cond": ["==", "$v2", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v2"},
                            {"op": "emit", "event": "from_ch2", "data": {}},
                        ],
                    }],
                },
                {
                    "id": "prod1", "submit_at": 15,
                    "ops": [{"op": "write", "var": "ch1", "val": 55}],
                },
            ],
        },
        "expect": {
            "must_commit": ["prod1", "consumer"],
            "expected_vars": {"ch1": 55, "ch2": 0, "out": 55},
            "min_parks": {"consumer": 1},
            "expected_events": [("consumer", "from_ch1")],
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "core_15_or_else_union_wait_wake_from_second",
        "category": "core",
        "description": "or_else union-waiter wakes on ch2 write and unsubscribes cleanly from ch1 too.",
        "workload": {
            "vars": {"ch1": 0, "ch2": 0, "out": 0},
            "transactions": [
                {
                    "id": "consumer", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [
                            {"op": "read", "var": "ch1", "into": "v1"},
                            {"op": "if", "cond": ["==", "$v1", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v1"},
                            {"op": "emit", "event": "from_ch1", "data": {}},
                        ],
                        "second": [
                            {"op": "read", "var": "ch2", "into": "v2"},
                            {"op": "if", "cond": ["==", "$v2", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v2"},
                            {"op": "emit", "event": "from_ch2", "data": {}},
                        ],
                    }],
                },
                {
                    "id": "prod2", "submit_at": 15,
                    "ops": [{"op": "write", "var": "ch2", "val": 88}],
                },
            ],
        },
        "expect": {
            "must_commit": ["prod2", "consumer"],
            "expected_vars": {"ch1": 0, "ch2": 88, "out": 88},
            "min_parks": {"consumer": 1},
            "expected_events": [("consumer", "from_ch2")],
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "core_16_cancel_parked_multi_tvar_waiter_cleanup",
        "category": "core",
        "description": "Cancelling a parked waiter subscribed to 3 TVars cleans all 3 watchlists with zero ghost wakeups.",
        "workload": {
            "vars": {"a": 0, "b": 0, "c": 0, "done": 0},
            "transactions": [
                {
                    "id": "waiter", "submit_at": 0, "cancel_at": 12,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "read", "var": "c", "into": "vc"},
                        {
                            "op": "if",
                            "cond": ["==", ["+", "$va", "$vb", "$vc"], 0],
                            "then": [{"op": "retry"}],
                        },
                        {"op": "write", "var": "done", "val": 1},
                    ],
                },
                {
                    "id": "late_writer", "submit_at": 18,
                    "ops": [
                        {"op": "write", "var": "a", "val": 1},
                        {"op": "write", "var": "b", "val": 2},
                        {"op": "write", "var": "c", "val": 3},
                    ],
                },
            ],
        },
        "expect": {
            "must_status": {"waiter": "cancelled", "late_writer": "committed"},
            "expected_vars": {"a": 1, "b": 2, "c": 3, "done": 0},
            "exact_attempts": {"waiter": 1},
            "min_parks": {"waiter": 1},
            "empty_watchlists": True,
        },
    })

    # =========================================================================
    # EDGE (18 cases)
    # =========================================================================
    cases.append({
        "id": "edge_01_nested_or_else_three_way_left",
        "category": "edge",
        "description": "Left-nested or_else(or_else(c1, c2), c3) waits on {c1, c2, c3} and wakes on c1.",
        "workload": {
            "vars": {"c1": 0, "c2": 0, "c3": 0, "out": 0},
            "transactions": [
                {
                    "id": "t_nest", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [{
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": "c1", "into": "v1"},
                                {"op": "if", "cond": ["==", "$v1", 0], "then": [{"op": "retry"}]},
                                {"op": "write", "var": "out", "val": "$v1"},
                            ],
                            "second": [
                                {"op": "read", "var": "c2", "into": "v2"},
                                {"op": "if", "cond": ["==", "$v2", 0], "then": [{"op": "retry"}]},
                                {"op": "write", "var": "out", "val": "$v2"},
                            ],
                        }],
                        "second": [
                            {"op": "read", "var": "c3", "into": "v3"},
                            {"op": "if", "cond": ["==", "$v3", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v3"},
                        ],
                    }],
                },
                {"id": "p1", "submit_at": 20, "ops": [{"op": "write", "var": "c1", "val": 101}]},
            ],
        },
        "expect": {
            "must_commit": ["p1", "t_nest"],
            "expected_vars": {"out": 101},
            "min_parks": {"t_nest": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "edge_02_nested_or_else_three_way_middle",
        "category": "edge",
        "description": "Right-nested or_else(c1, or_else(c2, c3)) waits on {c1, c2, c3} and wakes on c2.",
        "workload": {
            "vars": {"c1": 0, "c2": 0, "c3": 0, "out": 0},
            "transactions": [
                {
                    "id": "t_nest", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [
                            {"op": "read", "var": "c1", "into": "v1"},
                            {"op": "if", "cond": ["==", "$v1", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v1"},
                        ],
                        "second": [{
                            "op": "or_else",
                            "first": [
                                {"op": "read", "var": "c2", "into": "v2"},
                                {"op": "if", "cond": ["==", "$v2", 0], "then": [{"op": "retry"}]},
                                {"op": "write", "var": "out", "val": "$v2"},
                            ],
                            "second": [
                                {"op": "read", "var": "c3", "into": "v3"},
                                {"op": "if", "cond": ["==", "$v3", 0], "then": [{"op": "retry"}]},
                                {"op": "write", "var": "out", "val": "$v3"},
                            ],
                        }],
                    }],
                },
                {"id": "p2", "submit_at": 20, "ops": [{"op": "write", "var": "c2", "val": 202}]},
            ],
        },
        "expect": {
            "must_commit": ["p2", "t_nest"],
            "expected_vars": {"out": 202},
            "min_parks": {"t_nest": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "edge_03_or_else_preserves_outer_writes_and_emits",
        "category": "edge",
        "description": "Rolling back or_else first branch restores outer tentative writes, emits, and locals.",
        "workload": {
            "vars": {"log": 0, "bad": 0, "ch": 0, "out": 0},
            "transactions": [{
                "id": "t_outer", "submit_at": 0,
                "ops": [
                    {"op": "set", "into": "tag", "val": 7},
                    {"op": "write", "var": "log", "val": 1},
                    {"op": "emit", "event": "outer_start", "data": {"t": "$tag"}},
                    {
                        "op": "or_else",
                        "first": [
                            {"op": "set", "into": "tag", "val": 999},
                            {"op": "write", "var": "log", "val": 2},
                            {"op": "write", "var": "bad", "val": 9},
                            {"op": "emit", "event": "first_bad", "data": {}},
                            {"op": "read", "var": "ch", "into": "vc"},
                            {"op": "if", "cond": ["==", "$vc", 0], "then": [{"op": "retry"}]},
                        ],
                        "second": [
                            {"op": "read", "var": "log", "into": "vl"},
                            {"op": "write", "var": "out", "val": ["+", "$vl", "$tag"]},
                            {"op": "emit", "event": "second_done", "data": {"out": ["+", "$vl", "$tag"]}},
                        ],
                    },
                ],
            }],
        },
        "expect": {
            "must_commit": ["t_outer"],
            "expected_vars": {"log": 1, "bad": 0, "out": 8},
            "expected_events": [("t_outer", "outer_start"), ("t_outer", "second_done")],
            "forbidden_events": ["first_bad"],
        },
    })

    cases.append({
        "id": "edge_04_or_else_exception_propagates_no_fallback",
        "category": "edge",
        "description": "Explicit abort/assert inside or_else first branch propagates and does NOT run second.",
        "workload": {
            "vars": {"a": 1, "out": 0},
            "transactions": [{
                "id": "t_err", "submit_at": 0,
                "ops": [{
                    "op": "or_else",
                    "first": [
                        {"op": "write", "var": "a", "val": 99},
                        {"op": "emit", "event": "err_leak", "data": {}},
                        {"op": "abort", "reason": "fatal_in_first"},
                    ],
                    "second": [
                        {"op": "write", "var": "out", "val": 123},
                        {"op": "emit", "event": "wrong_fallback", "data": {}},
                    ],
                }],
            }],
        },
        "expect": {
            "must_status": {"t_err": "aborted"},
            "expected_vars": {"a": 1, "out": 0},
            "expected_versions": {"a": 0, "out": 0},
            "forbidden_events": ["err_leak", "wrong_fallback"],
        },
    })

    cases.append({
        "id": "edge_05_or_else_commit_validation_includes_first_readset",
        "category": "edge",
        "description": "Commit validation must include first branch read-set so concurrent unblock of first forces retry.",
        "workload": {
            "vars": {"ch1": 0, "out": 0},
            "transactions": [
                {
                    "id": "t_or", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [
                            {"op": "read", "var": "ch1", "into": "v1"},
                            {"op": "if", "cond": ["==", "$v1", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v1"},
                            {"op": "emit", "event": "took_first", "data": {}},
                        ],
                        "second": [
                            *_noops(5),
                            {"op": "write", "var": "out", "val": -1},
                            {"op": "emit", "event": "took_second", "data": {}},
                        ],
                    }],
                },
                {"id": "t_prod", "submit_at": 3, "ops": [{"op": "write", "var": "ch1", "val": 99}]},
            ],
        },
        "expect": {
            "must_commit": ["t_prod", "t_or"],
            "expected_vars": {"ch1": 99, "out": 99},
            "min_conflict_retries": {"t_or": 1},
            "expected_events": [("t_or", "took_first")],
            "forbidden_events": ["took_second"],
        },
    })

    cases.append({
        "id": "edge_06_or_else_stale_union_retry_from_first_branch",
        "category": "edge",
        "description": "When second branch retries after ch1 changed, stale union read-set forces immediate retry instead of park.",
        "workload": {
            "vars": {"ch1": 0, "ch2": 0, "out": 0},
            "transactions": [
                {
                    "id": "t_or", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [
                            {"op": "read", "var": "ch1", "into": "v1"},
                            {"op": "if", "cond": ["==", "$v1", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v1"},
                        ],
                        "second": [
                            {"op": "read", "var": "ch2", "into": "v2"},
                            *_noops(4),
                            {"op": "if", "cond": ["==", "$v2", 0], "then": [{"op": "retry"}]},
                            {"op": "write", "var": "out", "val": "$v2"},
                        ],
                    }],
                },
                {"id": "t_prod", "submit_at": 5, "ops": [{"op": "write", "var": "ch1", "val": 77}]},
            ],
        },
        "expect": {
            "must_commit": ["t_prod", "t_or"],
            "expected_vars": {"ch1": 77, "ch2": 0, "out": 77},
            "min_stale_retries": {"t_or": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "edge_07_opacity_aba_version_bump",
        "category": "edge",
        "description": "Versioned read-set validation catches ABA mutation (a: 10->20->10) while b changed.",
        "workload": {
            "vars": {"a": 10, "b": 10, "out": []},
            "transactions": [
                {
                    "id": "t_reader", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        *_noops(9),
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "write", "var": "out", "val": ["list", "$va", "$vb"]},
                    ],
                },
                {
                    "id": "t_ab", "submit_at": 0,
                    "ops": [
                        {"op": "write", "var": "a", "val": 20},
                        {"op": "write", "var": "b", "val": 0},
                    ],
                },
                {
                    "id": "t_ba", "submit_at": 6,
                    "ops": [{"op": "write", "var": "a", "val": 10}],
                },
            ],
        },
        "expect": {
            "must_commit": ["t_ab", "t_ba", "t_reader"],
            "expected_vars": {"a": 10, "b": 0, "out": [10, 0]},
            "expected_versions": {"a": 2, "b": 1, "out": 1},
            "min_conflict_retries": {"t_reader": 1},
        },
    })

    cases.append({
        "id": "edge_08_ryow_after_global_read_conflict_detected",
        "category": "edge",
        "description": "Buffering a write to a previously read TVar must NOT erase its global version check.",
        "workload": {
            "vars": {"a": 1, "b": 0},
            "transactions": [
                {
                    "id": "t1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "write", "var": "a", "val": ["+", "$va", 10]},
                        {"op": "read", "var": "a", "into": "va2"},
                        *_noops(3),
                        {"op": "write", "var": "b", "val": "$va2"},
                    ],
                },
                {
                    "id": "t2", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "write", "var": "a", "val": ["+", "$va", 100]},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["t2", "t1"],
            "expected_vars": {"a": 111, "b": 111},
            "min_conflict_retries": {"t1": 1},
        },
    })

    cases.append({
        "id": "edge_09_blind_write_no_spurious_conflict",
        "category": "edge",
        "description": "Concurrent blind writes and disjoint read-write serialize without spurious aborts.",
        "workload": {
            "vars": {"x": 0, "y": 5, "z": 0},
            "transactions": [
                {"id": "bw1", "submit_at": 0, "ops": [{"op": "write", "var": "x", "val": 10}]},
                {"id": "bw2", "submit_at": 0, "ops": [{"op": "write", "var": "x", "val": 20}]},
                {
                    "id": "disjoint", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "y", "into": "vy"},
                        {"op": "write", "var": "z", "val": ["*", "$vy", 3]},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["bw1", "bw2", "disjoint"],
            "expected_vars": {"y": 5, "z": 15},
            "invariants": [{"kind": "var_in", "var": "x", "allowed": [10, 20]}],
            "max_conflict_retries": {"bw1": 0, "bw2": 0, "disjoint": 0},
        },
    })

    cases.append({
        "id": "edge_10_snapshot_extension_disjoint_commit",
        "category": "edge",
        "description": "Disjoint TVar commit does NOT spuriously abort a concurrent transaction reading other TVars.",
        "workload": {
            "vars": {"a": 10, "b": 20, "c": 0, "out": 0},
            "transactions": [
                {
                    "id": "t_ab", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        *_noops(4),
                        {"op": "read", "var": "b", "into": "vb"},
                        {"op": "write", "var": "out", "val": ["+", "$va", "$vb"]},
                    ],
                },
                {
                    "id": "t_c", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "c", "into": "vc"},
                        {"op": "write", "var": "c", "val": 99},
                    ],
                },
            ],
        },
        "expect": {
            "must_commit": ["t_c", "t_ab"],
            "expected_vars": {"a": 10, "b": 20, "c": 99, "out": 30},
            "max_conflict_retries": {"t_ab": 0, "t_c": 0},
        },
    })

    cases.append({
        "id": "edge_11_cancel_one_of_three_shared_waiters",
        "category": "edge",
        "description": "Cancelling one waiter on a shared TVar must preserve and wake the other two waiters.",
        "workload": {
            "vars": {"sig": 0, "w1_ok": 0, "w2_ok": 0, "w3_ok": 0},
            "transactions": [
                {
                    "id": "w1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "sig", "into": "s"},
                        {"op": "if", "cond": ["==", "$s", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "w1_ok", "val": "$s"},
                    ],
                },
                {
                    "id": "w2", "submit_at": 0, "cancel_at": 15,
                    "ops": [
                        {"op": "read", "var": "sig", "into": "s"},
                        {"op": "if", "cond": ["==", "$s", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "w2_ok", "val": "$s"},
                    ],
                },
                {
                    "id": "w3", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "sig", "into": "s"},
                        {"op": "if", "cond": ["==", "$s", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "w3_ok", "val": "$s"},
                    ],
                },
                {"id": "signaler", "submit_at": 22, "ops": [{"op": "write", "var": "sig", "val": 9}]},
            ],
        },
        "expect": {
            "must_status": {"w1": "committed", "w2": "cancelled", "w3": "committed", "signaler": "committed"},
            "expected_vars": {"sig": 9, "w1_ok": 9, "w2_ok": 0, "w3_ok": 9},
            "exact_attempts": {"w2": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "edge_12_cancel_running_tx_discards_tentative_writes",
        "category": "edge",
        "description": "Cancelling a running transaction mid-attempt discards buffered writes and emits.",
        "workload": {
            "vars": {"x": 5, "y": 5},
            "transactions": [{
                "id": "t_mid", "submit_at": 0, "cancel_at": 3,
                "ops": [
                    {"op": "write", "var": "x", "val": 500},
                    {"op": "emit", "event": "mid_leak", "data": {}},
                    {"op": "write", "var": "y", "val": 600},
                    {"op": "noop"},
                    {"op": "noop"},
                ],
            }],
        },
        "expect": {
            "must_status": {"t_mid": "cancelled"},
            "expected_vars": {"x": 5, "y": 5},
            "expected_versions": {"x": 0, "y": 0},
            "forbidden_events": ["mid_leak"],
        },
    })

    cases.append({
        "id": "edge_13_cancel_before_submit_never_runs",
        "category": "edge",
        "description": "Transaction cancelled before submit_at never executes any attempt.",
        "workload": {
            "vars": {"x": 1},
            "transactions": [{
                "id": "t_never", "submit_at": 10, "cancel_at": 4,
                "ops": [
                    {"op": "write", "var": "x", "val": 99},
                    {"op": "emit", "event": "never_ev", "data": {}},
                ],
            }],
        },
        "expect": {
            "must_status": {"t_never": "cancelled"},
            "expected_vars": {"x": 1},
            "exact_attempts": {"t_never": 0},
            "forbidden_events": ["never_ev"],
        },
    })

    cases.append({
        "id": "edge_14_deadline_expiry_on_parked_waiter",
        "category": "edge",
        "description": "Deadline expiry removes parked multi-TVar waiter from all watchlists cleanly.",
        "workload": {
            "vars": {"a": 0, "b": 0, "flag": 0},
            "transactions": [
                {
                    "id": "t_to", "submit_at": 0, "deadline": 12,
                    "ops": [
                        {"op": "read", "var": "a", "into": "va"},
                        {"op": "read", "var": "b", "into": "vb"},
                        {
                            "op": "if",
                            "cond": ["==", ["+", "$va", "$vb"], 0],
                            "then": [{"op": "retry"}],
                        },
                        {"op": "write", "var": "flag", "val": 1},
                    ],
                },
                {
                    "id": "t_late", "submit_at": 18,
                    "ops": [
                        {"op": "write", "var": "a", "val": 3},
                        {"op": "write", "var": "b", "val": 4},
                    ],
                },
            ],
        },
        "expect": {
            "must_status": {"t_to": "timed_out", "t_late": "committed"},
            "expected_vars": {"a": 3, "b": 4, "flag": 0},
            "min_parks": {"t_to": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "edge_15_escalated_tx_calls_retry_releases_reservation",
        "category": "edge",
        "description": "Escalated reserved tx calling retry() must release reservation so opener can wake it.",
        "workload": {
            "vars": {"v0": 0, "gate": 0, "done": -1},
            "config": {"max_ticks": 200, "quantum": 1, "starvation_threshold": 2},
            "transactions": [
                {
                    "id": "t_esc", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "v0", "into": "x1"},
                        *_noops(4),
                        {"op": "read", "var": "v0", "into": "x2"},
                        {"op": "read", "var": "gate", "into": "g"},
                        {"op": "if", "cond": ["==", "$g", 0], "then": [{"op": "retry"}]},
                        {"op": "write", "var": "done", "val": "$x2"},
                    ],
                },
                {
                    "id": "w1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "v0", "into": "x"},
                        {"op": "write", "var": "v0", "val": ["+", "$x", 1]},
                    ],
                },
                {
                    "id": "w2", "submit_at": 11,
                    "ops": [
                        {"op": "read", "var": "v0", "into": "x"},
                        {"op": "write", "var": "v0", "val": ["+", "$x", 1]},
                    ],
                },
                {
                    "id": "t_opener", "submit_at": 20,
                    "ops": [{"op": "write", "var": "gate", "val": 1}],
                },
            ],
        },
        "expect": {
            "must_commit": ["w1", "w2", "t_opener", "t_esc"],
            "expected_vars": {"v0": 2, "gate": 1, "done": 2},
            "min_conflict_retries": {"t_esc": 2},
            "min_parks": {"t_esc": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "edge_16_escalated_tx_cancelled_releases_reservation",
        "category": "edge",
        "description": "Cancelling a tx holding contention reservation releases it so queued txs commit.",
        "workload": {
            "vars": {"v0": 0, "out": 0},
            "config": {"max_ticks": 200, "quantum": 1, "starvation_threshold": 2},
            "transactions": [
                {
                    "id": "t_victim", "submit_at": 0, "cancel_at": 27,
                    "ops": [
                        {"op": "read", "var": "v0", "into": "x"},
                        *_noops(6),
                        {"op": "read", "var": "v0", "into": "x2"},
                        {"op": "write", "var": "v0", "val": 999},
                    ],
                },
                {
                    "id": "w1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "v0", "into": "x"},
                        {"op": "write", "var": "v0", "val": ["+", "$x", 1]},
                    ],
                },
                {
                    "id": "w2", "submit_at": 13,
                    "ops": [
                        {"op": "read", "var": "v0", "into": "x"},
                        {"op": "write", "var": "v0", "val": ["+", "$x", 1]},
                    ],
                },
                {
                    "id": "t_after", "submit_at": 24,
                    "ops": [
                        {"op": "read", "var": "v0", "into": "x"},
                        {"op": "write", "var": "out", "val": ["+", "$x", 10]},
                    ],
                },
            ],
        },
        "expect": {
            "must_status": {
                "w1": "committed",
                "w2": "committed",
                "t_victim": "cancelled",
                "t_after": "committed",
            },
            "expected_vars": {"v0": 2, "out": 12},
            "min_conflict_retries": {"t_victim": 2},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "edge_17_retry_with_empty_readset_cancelled_cleanly",
        "category": "edge",
        "description": "Top-level retry() with empty read-set parks safely and cleans up on cancellation.",
        "workload": {
            "vars": {"x": 0},
            "transactions": [
                {
                    "id": "t_empty_retry", "submit_at": 0, "cancel_at": 8,
                    "ops": [
                        {"op": "write", "var": "x", "val": 42},
                        {"op": "retry"},
                    ],
                },
                {"id": "t_ok", "submit_at": 2, "ops": [{"op": "write", "var": "x", "val": 7}]},
            ],
        },
        "expect": {
            "must_status": {"t_empty_retry": "cancelled", "t_ok": "committed"},
            "expected_vars": {"x": 7},
            "min_parks": {"t_empty_retry": 1},
            "empty_watchlists": True,
        },
    })

    cases.append({
        "id": "edge_18_multi_item_bounded_channel_pipeline",
        "category": "edge",
        "description": "End-to-end stress test combining 2 channels, or_else consumer, opacity auditor, and cancelled waiter.",
        "workload": {
            "vars": {"q1": [], "q2": [], "consumed": [], "produced": 0, "audit_ok": 0},
            "config": {"max_ticks": 300, "quantum": 1, "starvation_threshold": 3},
            "transactions": [
                {
                    "id": "cons_or", "submit_at": 0,
                    "ops": [{
                        "op": "or_else",
                        "first": [
                            {"op": "read", "var": "q1", "into": "vq1"},
                            {"op": "if", "cond": ["==", ["len", "$vq1"], 0], "then": [{"op": "retry"}]},
                            {"op": "set", "into": "it", "val": ["head", "$vq1"]},
                            {"op": "write", "var": "q1", "val": ["tail", "$vq1"]},
                            {"op": "read", "var": "consumed", "into": "vc"},
                            {"op": "write", "var": "consumed", "val": ["append", "$vc", "$it"]},
                            {"op": "emit", "event": "cons_or_q1", "data": {"item": "$it"}},
                        ],
                        "second": [
                            {"op": "read", "var": "q2", "into": "vq2"},
                            {"op": "if", "cond": ["==", ["len", "$vq2"], 0], "then": [{"op": "retry"}]},
                            {"op": "set", "into": "it", "val": ["head", "$vq2"]},
                            {"op": "write", "var": "q2", "val": ["tail", "$vq2"]},
                            {"op": "read", "var": "consumed", "into": "vc"},
                            {"op": "write", "var": "consumed", "val": ["append", "$vc", "$it"]},
                            {"op": "emit", "event": "cons_or_q2", "data": {"item": "$it"}},
                        ],
                    }],
                },
                {
                    "id": "cons_q1", "submit_at": 0,
                    "ops": [
                        {"op": "read", "var": "q1", "into": "vq1"},
                        {"op": "if", "cond": ["==", ["len", "$vq1"], 0], "then": [{"op": "retry"}]},
                        {"op": "set", "into": "it", "val": ["head", "$vq1"]},
                        {"op": "write", "var": "q1", "val": ["tail", "$vq1"]},
                        {"op": "read", "var": "consumed", "into": "vc"},
                        {"op": "write", "var": "consumed", "val": ["append", "$vc", "$it"]},
                        {"op": "emit", "event": "cons_q1", "data": {"item": "$it"}},
                    ],
                },
                {
                    "id": "ghost_waiter", "submit_at": 0, "cancel_at": 14,
                    "ops": [
                        {"op": "read", "var": "q1", "into": "vq1"},
                        {"op": "read", "var": "q2", "into": "vq2"},
                        {
                            "op": "if",
                            "cond": ["==", ["+", ["len", "$vq1"], ["len", "$vq2"]], 0],
                            "then": [{"op": "retry"}],
                        },
                        {"op": "emit", "event": "ghost_should_not_fire", "data": {}},
                    ],
                },
                {
                    "id": "prod_q2", "submit_at": 18,
                    "ops": [
                        {"op": "read", "var": "q2", "into": "vq2"},
                        {"op": "read", "var": "produced", "into": "p"},
                        {"op": "write", "var": "q2", "val": ["append", "$vq2", "item_B"]},
                        {"op": "write", "var": "produced", "val": ["+", "$p", 1]},
                    ],
                },
                {
                    "id": "prod_q1", "submit_at": 22,
                    "ops": [
                        {"op": "read", "var": "q1", "into": "vq1"},
                        {"op": "read", "var": "produced", "into": "p"},
                        {"op": "write", "var": "q1", "val": ["append", "$vq1", "item_A"]},
                        {"op": "write", "var": "produced", "val": ["+", "$p", 1]},
                    ],
                },
                {
                    "id": "auditor", "submit_at": 20,
                    "ops": [
                        {"op": "read", "var": "q1", "into": "vq1"},
                        {"op": "noop"},
                        {"op": "read", "var": "q2", "into": "vq2"},
                        {"op": "noop"},
                        {"op": "read", "var": "consumed", "into": "vc"},
                        {"op": "read", "var": "produced", "into": "vp"},
                        {
                            "op": "assert",
                            "cond": ["==", ["+", ["len", "$vq1"], ["len", "$vq2"], ["len", "$vc"]], "$vp"],
                            "msg": "conservation broken",
                        },
                        {"op": "write", "var": "audit_ok", "val": 1},
                    ],
                },
            ],
        },
        "expect": {
            "must_status": {
                "ghost_waiter": "cancelled",
                "prod_q2": "committed",
                "prod_q1": "committed",
                "cons_or": "committed",
                "cons_q1": "committed",
                "auditor": "committed",
            },
            "expected_vars": {"q1": [], "q2": [], "produced": 2, "audit_ok": 1},
            "invariants": [{
                "kind": "queue_conservation",
                "queues": ["q1", "q2"],
                "consumed": "consumed",
                "produced": "produced",
            }],
            "forbidden_events": ["ghost_should_not_fire"],
            "empty_watchlists": True,
        },
    })

    assert len(cases) == 40, f"Expected 40 cases, got {len(cases)}"
    return cases
