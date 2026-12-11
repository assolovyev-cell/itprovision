"""Install only the pinned finance candidate into the isolated CI cluster."""
from hashlib import sha256
import os
from pathlib import Path

from db import connect, require_test_target

EXPECTED_SHA256 = "7dd3fdf5e9e3b604c04e6b6dab525a15ddb30cd381dc3e5dbfaa78d314bbae32"
FILE = Path(__file__).resolve().parents[1] / "G1-MIG-01/candidates/MVP-FINANCE-04.sql"


def main():
    if os.getenv("ITPROVISION_FINANCE_DISPOSABLE_SCHEMA") != EXPECTED_SHA256:
        raise RuntimeError("Dedicated finance CI approval hash missing")
    require_test_target()
    payload = FILE.read_bytes()
    if sha256(payload).hexdigest() != EXPECTED_SHA256:
        raise RuntimeError("Unexpected finance migration artifact")
    with connect(purpose="integration") as conn:
        if conn.execute("SELECT to_regclass('public.finance_tax_profiles') AS present").fetchone()["present"]:
            raise RuntimeError("Finance candidate already installed")
        conn.execute(payload.decode("utf-8"))


if __name__ == "__main__":
    main()
