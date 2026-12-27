# Environment & Runtime Constraints (`runtime-tx-retry-22611`)

## Runtime Requirements
- **Language**: Python **3.9+** (`from __future__ import annotations` enabled across all modules).
- **Dependencies**: **Zero third-party packages** — strictly Python standard library only (`copy`, `collections`, `dataclasses`, `importlib`, `json`, `operator`, `pathlib`, `shutil`, `subprocess`, `sys`, `tempfile`, `traceback`, `typing`, `unittest`).
- **Operating Systems**: Cross-platform — verified natively on **macOS** and **Linux**. Neither `engine.py`, `tests/runner.py`, nor `verify.py` restricts `sys.platform` or pins an exact Python minor version.
- **Assertions Enabled**: Execute Python without `-O` (`__debug__ == True`).
- **Network Access**: Fully offline; zero network calls during execution or verification.
- **Determinism**: Zero randomness, zero OS threads, zero wall-clock dependencies. Identical workloads produce byte-identical JSON traces across repeated runs.

## Container Image (Harbor)
- `environment/Dockerfile` uses `python:3.12-slim` with `starter/` copied to `/app` and validates `starter/test_base.py` during image build.
- For local non-Docker verification on macOS or Linux, invoke:
  ```bash
  python3 verify.py --all --skip-frozen
  ```
