"""DB/schema readiness; scheduler heartbeat; worker check is not job progress."""
import sys
import os
from db import connect
from config_guard import assert_worker_ready

if sys.argv[1] == "worker":
    assert_worker_ready()
with connect() as conn:
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE version='010_publisher_creatium.sql'").fetchone()
    if sys.argv[1] == "scheduler":
        seconds = max(120, int(os.getenv("SCHEDULER_POLL_SECONDS", "30")) * 4)
        assert conn.execute("SELECT 1 FROM sync_scheduler_state WHERE component='scheduler' AND status='running' AND heartbeat_at > now() - %s * interval '1 second'", (seconds,)).fetchone()
