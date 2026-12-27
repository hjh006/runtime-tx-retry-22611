#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent
STARTER_DIR = ROOT_DIR / "starter"
SOLUTION_DIR = ROOT_DIR / "solution"
TESTS_DIR = ROOT_DIR / "tests"
TRIAL_DIR = ROOT_DIR / "trial"

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import cases as cases_mod  # noqa: E402
import runner as runner_mod  # noqa: E402


REQUIRED_REPO_FILES = [
    "README.md",
    "task.md",
    "instruction.md",
    "task.toml",
    "ENVIRONMENT.md",
    "RUBRIC.md",
    "BLOCKING.md",
    "SOURCES.md",
    "verify.py",
    "environment/Dockerfile",
    "starter/README.md",
    "starter/SEED.txt",
    "starter/sample.json",
    "starter/engine.py",
    "starter/test_base.py",
    "solution/engine.py",
    "solution/test.py",
    "solution/notes.md",
    "solution/answer.patch",
    "solution/solve.sh",
    "solution/review.json",
    "tests/oracle.py",
    "tests/cases.py",
    "tests/mutation.json",
    "tests/weights.json",
    "tests/runner.py",
    "tests/test.sh",
]


def check_runtime_env() -> List[str]:
    errors: List[str] = []
    if sys.version_info < (3, 9):
        errors.append(f"Python >= 3.9 required, got {sys.version}")
    if not __debug__:
        errors.append("Python must not be invoked with -O (assertions disabled)")
    return errors


def check_repo_layout() -> List[str]:
    missing = [rel for rel in REQUIRED_REPO_FILES if not (ROOT_DIR / rel).is_file()]
    return [f"Missing required benchmark file: {m}" for m in missing]


def check_answer_patch() -> List[str]:
    patch_path = SOLUTION_DIR / "answer.patch"
    if not patch_path.is_file():
        return ["solution/answer.patch missing"]
    patch_bin = shutil.which("patch")
    if patch_bin is None:
        return []
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / "engine.py"
        shutil.copy2(STARTER_DIR / "engine.py", target)
        proc = subprocess.run(
            [patch_bin, "-p0", str(target)],
            input=patch_path.read_bytes(),
            capture_output=True,
        )
        if proc.returncode != 0:
            return [f"answer.patch failed to apply cleanly: {proc.stderr.decode('utf-8', 'replace')}"]
        if target.read_bytes() != (SOLUTION_DIR / "engine.py").read_bytes():
            return ["Patched starter/engine.py does not match solution/engine.py"]
    return []


def run_solution_unit_tests() -> Dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "solution/test.py", "-v"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
    )
    ok = proc.returncode == 0
    return {
        "success": ok,
        "returncode": proc.returncode,
        "output": (proc.stdout + "\n" + proc.stderr).strip(),
    }


def build_mutant_dir(temp_root: Path) -> Tuple[Path, Dict[str, Any]]:
    mut_cfg = json.loads((TESTS_DIR / "mutation.json").read_text(encoding="utf-8"))
    target_rel = mut_cfg.get("target_file", "engine.py")
    src = (SOLUTION_DIR / target_rel).read_text(encoding="utf-8")
    mutated = src
    for rep in mut_cfg.get("replacements") or []:
        old = rep["old"]
        new = rep["new"]
        if old not in mutated:
            raise RuntimeError(f"Mutation replacement snippet not found in solution/{target_rel}")
        mutated = mutated.replace(old, new, 1)
    if mutated == src:
        raise RuntimeError("Mutation produced no change to solution source")
    mut_dir = temp_root / "mutant"
    mut_dir.mkdir(parents=True, exist_ok=True)
    (mut_dir / target_rel).write_text(mutated, encoding="utf-8")
    return mut_dir, mut_cfg


def check_frozen_container() -> List[str]:
    """Verify tests/frozen.json SHA-256 manifest if present, plus Dockerfile existence."""
    errors: List[str] = []
    dockerfile = ROOT_DIR / "environment" / "Dockerfile"
    if not dockerfile.is_file():
        errors.append("environment/Dockerfile missing")
    frozen_path = TESTS_DIR / "frozen.json"
    if frozen_path.is_file():
        import hashlib

        frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
        for rel, expected_sha in sorted(frozen.items()):
            p = ROOT_DIR / rel
            if not p.is_file() or p.is_symlink():
                errors.append(f"B0: missing frozen file {rel}")
                continue
            actual_sha = hashlib.sha256(p.read_bytes()).hexdigest()
            if actual_sha != expected_sha:
                errors.append(f"B0: sha256 mismatch for {rel}")
    return errors


def run_all(skip_frozen: bool = False, emit_json: bool = False) -> int:
    env_errors = check_runtime_env()
    layout_errors = check_repo_layout()
    patch_errors = check_answer_patch()
    frozen_errors = [] if skip_frozen else check_frozen_container()

    targets: Tuple[str, ...] = (
        ("starter", "solution", "mutant", "trial")
        if (TRIAL_DIR / "engine.py").is_file()
        else ("starter", "solution", "mutant")
    )

    report: Dict[str, Any] = {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "targets": list(targets),
        "env_errors": env_errors,
        "layout_errors": layout_errors,
        "patch_errors": patch_errors,
        "frozen_errors": frozen_errors,
        "evaluations": {},
        "passed": False,
    }

    overall_ok = not (env_errors or layout_errors or patch_errors or frozen_errors)

    with tempfile.TemporaryDirectory() as td:
        temp_root = Path(td)
        for target in targets:
            if target == "starter":
                summary = runner_mod.evaluate_candidate(STARTER_DIR, run_base=True)
                base_ok = bool(summary["base"] and summary["base"]["success"])
                hidden_fails = summary["cases_passed"] < summary["cases_total"]
                target_ok = base_ok and hidden_fails
                summary["verdict"] = "PASS (base green, missing STM features fail hidden suite)" if target_ok else "FAIL"
                report["evaluations"]["starter"] = summary
                if not target_ok:
                    overall_ok = False
            elif target == "solution":
                summary = runner_mod.evaluate_candidate(SOLUTION_DIR, run_base=True)
                sol_tests = run_solution_unit_tests()
                summary["solution_tests"] = {
                    "success": sol_tests["success"],
                    "returncode": sol_tests["returncode"],
                }
                base_ok = bool(summary["base"] and summary["base"]["success"])
                hidden_ok = summary["cases_passed"] == summary["cases_total"]
                no_blockers = not summary["blockers"]
                target_ok = base_ok and hidden_ok and no_blockers and sol_tests["success"] and summary["determinism_ok"]
                summary["verdict"] = "PASS (100% base + solution + hidden, 0 blockers)" if target_ok else "FAIL"
                report["evaluations"]["solution"] = summary
                if not target_ok:
                    overall_ok = False
            elif target == "mutant":
                mut_dir, mut_cfg = build_mutant_dir(temp_root)
                summary = runner_mod.evaluate_candidate(mut_dir, run_base=True)
                caught = summary["cases_passed"] < summary["cases_total"]
                summary["mutation_id"] = mut_cfg.get("id")
                summary["caught_by"] = [r["id"] for r in summary["results"] if not r["passed"]]
                summary["verdict"] = (
                    f"PASS (caught by {len(summary['caught_by'])} hidden cases)" if caught else "FAIL (mutant escaped!)"
                )
                report["evaluations"]["mutant"] = summary
                if not caught:
                    overall_ok = False
            elif target == "trial":
                summary = runner_mod.evaluate_candidate(TRIAL_DIR, run_base=True)
                summary["verdict"] = (
                    "PASS"
                    if (
                        summary["cases_passed"] == summary["cases_total"]
                        and not summary["blockers"]
                        and bool(summary["base"] and summary["base"]["success"])
                    )
                    else "INCOMPLETE"
                )
                report["evaluations"]["trial"] = summary

    report["passed"] = overall_ok

    if emit_json:
        print(json.dumps(report, indent=2))
    else:
        print(f"=== ClawHunt B6 Benchmark Verifier (Order #22611: runtime-tx-retry-22611) ===")
        print(f"Runtime: Python {report['python']} on {report['platform']} | Targets: {', '.join(targets)}")
        for label, errs in (
            ("Environment", env_errors),
            ("Repo layout", layout_errors),
            ("answer.patch", patch_errors),
            ("Frozen check", frozen_errors),
        ):
            status = "OK" if not errs else f"FAIL ({len(errs)})"
            print(f"  [{status}] {label}")
            for e in errs:
                print(f"       - {e}")

        print()
        for target in targets:
            ev = report["evaluations"][target]
            b = ev.get("base")
            b_str = f"{b['passed']}/{b['total']}" if b else "skipped"
            extra = ""
            if target == "solution":
                st = ev.get("solution_tests", {})
                extra = f" | solution/test.py: {'PASS' if st.get('success') else 'FAIL'}"
            elif target == "mutant":
                extra = f" | caught_by: {len(ev.get('caught_by', []))} cases ({ev.get('mutation_id')})"
            print(
                f"[{target.upper():8s}] base={b_str} | hidden={ev['cases_passed']}/{ev['cases_total']} "
                f"({ev['weighted_score']:.2f}%) | blockers={ev['blockers']}{extra}"
            )
            print(f"           verdict: {ev['verdict']}")
            if target == "solution" and ev["cases_passed"] < ev["cases_total"]:
                for r in ev["results"]:
                    if not r["passed"]:
                        print(f"           [FAIL] {r['id']}: {r['errors'][0]}")
        print()
        print(f"OVERALL VERIFICATION: {'PASS' if overall_ok else 'FAIL'}")

    return 0 if overall_ok else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Offline verifier for runtime-tx-retry-22611 STM benchmark.")
    parser.add_argument("--all", action="store_true", help="Run full verification across starter, solution, mutant (and trial if present)")
    parser.add_argument("--list", action="store_true", help="List all hidden benchmark cases")
    parser.add_argument("--case", default=None, help="Run a single hidden case ID")
    parser.add_argument("--candidate", default=None, help="Evaluate a specific candidate directory")
    parser.add_argument("--skip-frozen", action="store_true", help="Skip frozen Docker container checks")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    if args.list:
        all_cases = cases_mod.get_cases()
        counts: Dict[str, int] = {}
        for c in all_cases:
            counts[c["category"]] = counts.get(c["category"], 0) + 1
        print(f"Total cases: {len(all_cases)} ({counts})")
        for idx, c in enumerate(all_cases, start=1):
            print(f"{idx:2d}. [{c['category']:6s}] {c['id']} — {c['description']}")
        return 0

    if args.case and not args.all:
        cand_dir = Path(args.candidate).resolve() if args.candidate else SOLUTION_DIR
        summary = runner_mod.evaluate_candidate(cand_dir, case_id=args.case, run_base=False)
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            r = summary["results"][0]
            print(f"[{r['id']}] ({r['category']}) on {cand_dir}: {'PASS' if r['passed'] else 'FAIL'}")
            for err in r["errors"]:
                print(f"  - {err}")
        return 0 if summary["cases_passed"] == summary["cases_total"] and not summary["blockers"] else 1

    if args.candidate and not args.all:
        cand_dir = Path(args.candidate).resolve()
        summary = runner_mod.evaluate_candidate(cand_dir, run_base=True)
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            b = summary["base"]
            print(f"Candidate: {cand_dir}")
            print(f"Base tests: {b['passed']}/{b['total']} ({'PASS' if b['success'] else 'FAIL'})")
            print(
                f"Hidden cases: {summary['cases_passed']}/{summary['cases_total']} "
                f"({summary['weighted_score']:.2f}%) | Blockers: {summary['blockers']}"
            )
            for r in summary["results"]:
                if not r["passed"]:
                    print(f"  [FAIL] {r['id']}: {r['errors'][0]}")
        ok = (
            summary["cases_passed"] == summary["cases_total"]
            and not summary["blockers"]
            and bool(summary["base"] and summary["base"]["success"])
        )
        return 0 if ok else 1

    if args.all:
        return run_all(skip_frozen=args.skip_frozen, emit_json=args.json)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
