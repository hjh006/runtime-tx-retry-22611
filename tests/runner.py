from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import sys
import traceback
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

TESTS_DIR = Path(__file__).resolve().parent
ROOT_DIR = TESTS_DIR.parent
STARTER_DIR = ROOT_DIR / "starter"

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import cases as cases_mod  # noqa: E402
import oracle as oracle_mod  # noqa: E402


def load_candidate_module(candidate_dir: Path) -> Any:
    engine_path = candidate_dir / "engine.py"
    if not engine_path.is_file():
        raise FileNotFoundError(f"Candidate engine.py not found at {engine_path}")
    mod_name = f"candidate_engine_{abs(hash(str(engine_path.resolve())))}"
    spec = importlib.util.spec_from_file_location(mod_name, str(engine_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {engine_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def run_base_tests(candidate_dir: Path) -> Dict[str, Any]:
    """Execute starter/test_base.py against the candidate's engine.py."""
    base_test_path = STARTER_DIR / "test_base.py"
    engine_mod = load_candidate_module(candidate_dir)

    prev_engine = sys.modules.get("engine")
    sys.modules["engine"] = engine_mod
    try:
        spec = importlib.util.spec_from_file_location("base_test_runner_mod", str(base_test_path))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load {base_test_path}")
        test_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(test_mod)
        test_mod.HERE = candidate_dir.resolve()
        suite = unittest.defaultTestLoader.loadTestsFromModule(test_mod)
        result = unittest.TestResult()
        suite.run(result)
        failures = [f"{t}: {tb}" for t, tb in result.failures]
        errors = [f"{t}: {tb}" for t, tb in result.errors]
        total = result.testsRun
        passed = total - len(failures) - len(errors)
        return {
            "total": total,
            "passed": passed,
            "failed": len(failures) + len(errors),
            "success": result.wasSuccessful() and total > 0,
            "failures": failures + errors,
        }
    finally:
        if prev_engine is None:
            sys.modules.pop("engine", None)
        else:
            sys.modules["engine"] = prev_engine


def evaluate_candidate(
    candidate_dir: Path,
    case_id: Optional[str] = None,
    run_base: bool = True,
) -> Dict[str, Any]:
    """Evaluate a candidate directory against base tests, hidden cases, and determinism."""
    weights_cfg = json.loads((TESTS_DIR / "weights.json").read_text(encoding="utf-8"))
    all_cases = cases_mod.get_cases()
    if case_id is not None:
        selected = [c for c in all_cases if c["id"] == case_id]
        if not selected:
            raise ValueError(f"Unknown case id: {case_id!r}")
    else:
        selected = all_cases

    blockers: List[str] = []

    def add_blocker(name: str) -> None:
        if name not in blockers:
            blockers.append(name)

    base_summary: Optional[Dict[str, Any]] = None
    if run_base:
        try:
            base_summary = run_base_tests(candidate_dir)
            if not base_summary["success"]:
                add_blocker("base_regression")
        except Exception as exc:
            base_summary = {
                "total": 0,
                "passed": 0,
                "failed": 1,
                "success": False,
                "failures": [f"Base test import/exec error: {exc}"],
            }
            add_blocker("runtime_crash")

    try:
        engine_mod = load_candidate_module(candidate_dir)
    except Exception as exc:
        add_blocker("runtime_crash")
        return {
            "candidate": str(candidate_dir),
            "base": base_summary,
            "cases_total": len(selected),
            "cases_passed": 0,
            "weighted_score": 0.0,
            "category_scores": {},
            "blockers": blockers,
            "results": [{"id": "import", "category": "core", "passed": False, "errors": [str(exc)], "blockers": ["runtime_crash"]}],
        }

    case_results: List[Dict[str, Any]] = []
    cat_counts: Dict[str, Dict[str, int]] = {
        cat: {"passed": 0, "total": 0} for cat in weights_cfg["categories"]
    }

    for case in selected:
        cid = case["id"]
        cat = case["category"]
        cat_counts.setdefault(cat, {"passed": 0, "total": 0})
        cat_counts[cat]["total"] += 1
        try:
            res = engine_mod.run(copy.deepcopy(case["workload"]))
            verdict = oracle_mod.verify_result(case["workload"], res, case.get("expect"))
        except Exception:
            verdict = {
                "passed": False,
                "errors": [traceback.format_exc()],
                "blockers": ["runtime_crash"],
            }

        if verdict["passed"]:
            cat_counts[cat]["passed"] += 1
        for b in verdict["blockers"]:
            add_blocker(b)

        case_results.append({
            "id": cid,
            "category": cat,
            "passed": verdict["passed"],
            "errors": verdict["errors"],
            "blockers": verdict["blockers"],
        })

    # Determinism check on full suite runs (run stress case twice, require identical JSON)
    determinism_ok = True
    if case_id is None:
        stress_cases = [c for c in all_cases if c["id"] == "edge_18_multi_item_bounded_channel_pipeline"]
        if stress_cases:
            try:
                w = stress_cases[0]["workload"]
                out1 = json.dumps(engine_mod.run(copy.deepcopy(w)), sort_keys=True)
                out2 = json.dumps(engine_mod.run(copy.deepcopy(w)), sort_keys=True)
                if out1 != out2:
                    determinism_ok = False
                    add_blocker("non_determinism")
            except Exception:
                determinism_ok = False
                add_blocker("runtime_crash")

    weighted_score = 0.0
    category_scores: Dict[str, Dict[str, Any]] = {}
    if case_id is None:
        for cat, meta in weights_cfg["categories"].items():
            tot = cat_counts[cat]["total"]
            pas = cat_counts[cat]["passed"]
            rate = (pas / tot) if tot else 0.0
            weighted_score += rate * float(meta["weight"])
            category_scores[cat] = {
                "passed": pas,
                "total": tot,
                "rate": round(rate, 4),
                "weight": float(meta["weight"]),
            }
    else:
        tot = len(case_results)
        pas = sum(1 for r in case_results if r["passed"])
        weighted_score = (pas / tot) if tot else 0.0

    passed_count = sum(1 for r in case_results if r["passed"])
    return {
        "candidate": str(candidate_dir),
        "base": base_summary,
        "cases_total": len(case_results),
        "cases_passed": passed_count,
        "weighted_score": round(weighted_score * 100.0, 2),
        "category_scores": category_scores,
        "determinism_ok": determinism_ok,
        "blockers": blockers,
        "results": case_results,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run STM benchmark hidden test suite.")
    parser.add_argument("--candidate", required=True, help="Directory containing engine.py")
    parser.add_argument("--case", default=None, help="Run a single case ID")
    parser.add_argument("--no-base", action="store_true", help="Skip starter/test_base.py")
    parser.add_argument("--json", action="store_true", help="Emit full JSON summary")
    args = parser.parse_args(argv)

    summary = evaluate_candidate(
        Path(args.candidate).resolve(),
        case_id=args.case,
        run_base=not args.no_base,
    )
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"Candidate: {summary['candidate']}")
        if summary["base"] is not None:
            b = summary["base"]
            print(f"Base tests: {b['passed']}/{b['total']} ({'PASS' if b['success'] else 'FAIL'})")
        print(
            f"Hidden cases: {summary['cases_passed']}/{summary['cases_total']} "
            f"| Weighted score: {summary['weighted_score']:.2f}% | Blockers: {summary['blockers']}"
        )
        for cat, cs in summary["category_scores"].items():
            print(f"  - {cat}: {cs['passed']}/{cs['total']} ({cs['rate'] * 100:.1f}%, weight {cs['weight'] * 100:.0f}%)")
        failed = [r for r in summary["results"] if not r["passed"]]
        if failed:
            print("Failed cases:")
            for r in failed[:15]:
                err = r["errors"][0].splitlines()[0] if r["errors"] else "unknown"
                print(f"  [FAIL] {r['id']}: {err}")
            if len(failed) > 15:
                print(f"  ... and {len(failed) - 15} more")

    ok = (
        summary["cases_passed"] == summary["cases_total"]
        and not summary["blockers"]
        and (summary["base"] is None or summary["base"]["success"])
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
