#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${1:-/app}"

mkdir -p "${TARGET_DIR}"

if [ -f "${TARGET_DIR}/engine.py" ] && [ -f "${SCRIPT_DIR}/answer.patch" ] && command -v patch >/dev/null 2>&1; then
  if patch --dry-run -p0 "${TARGET_DIR}/engine.py" < "${SCRIPT_DIR}/answer.patch" >/dev/null 2>&1; then
    patch -p0 "${TARGET_DIR}/engine.py" < "${SCRIPT_DIR}/answer.patch"
    echo "Applied solution/answer.patch to ${TARGET_DIR}/engine.py"
    exit 0
  fi
fi

cp "${SCRIPT_DIR}/engine.py" "${TARGET_DIR}/engine.py"
echo "Installed solution/engine.py to ${TARGET_DIR}/engine.py"
