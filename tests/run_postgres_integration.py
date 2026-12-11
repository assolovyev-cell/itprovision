"""Run regression on an already provisioned disposable PostgreSQL database."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from db import connect, require_test_target


def main() -> int:
    require_test_target()
    with connect(purpose="integration"):
        pass
    child_env = os.environ.copy()
    for name in ("DATABASE_ADMIN_URL", "POSTGRES_PASSWORD", "POSTGRES_PASSWORD_FILE",
                 "ITPROVISION_MIGRATION_APPROVAL_FILE"):
        child_env.pop(name, None)
    return subprocess.run(
        [sys.executable, "-u", str(Path(__file__).with_name("postgres_integration.py"))],
        env=child_env, check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
