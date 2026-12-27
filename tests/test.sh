#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CANDIDATE_DIR="${CANDIDATE_DIR:-/app}"
if [ ! -f "${CANDIDATE_DIR}/engine.py" ] && [ -f "${SCRIPT_DIR}/../solution/engine.py" ]; then
  CANDIDATE_DIR="${SCRIPT_DIR}/../solution"
fi

REPORT_JSON="$(python3 "${SCRIPT_DIR}/runner.py" --candidate "${CANDIDATE_DIR}" --json || true)"
printf '%s\n' "${REPORT_JSON}"

if [ -d "/logs/verifier" ]; then
  printf '%s\n' "${REPORT_JSON}" > /logs/verifier/report.json
  python3 -c '
import json, sys
data = json.loads(sys.stdin.read())
passed = (
    data["cases_passed"] == data["cases_total"]
    and not data["blockers"]
    and (data["base"] is None or data["base"]["success"])
)
reward = 1.0 if passed else 0.0
with open("/logs/verifier/reward.txt", "w", encoding="utf-8") as f:
    f.write(f"{reward}\n")
sys.exit(0 if passed else 1)
' <<< "${REPORT_JSON}"
else
  python3 -c '
import json, sys
data = json.loads(sys.stdin.read())
passed = (
    data["cases_passed"] == data["cases_total"]
    and not data["blockers"]
    and (data["base"] is None or data["base"]["success"])
)
sys.exit(0 if passed else 1)
' <<< "${REPORT_JSON}"
fi
