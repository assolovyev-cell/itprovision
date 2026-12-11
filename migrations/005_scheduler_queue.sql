-- ITProvision 0.6.2: PostgreSQL-backed scheduler queue.
CREATE TABLE IF NOT EXISTS sync_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_id BIGINT NOT NULL REFERENCES suppliers(id) ON DELETE RESTRICT,
    job_type TEXT NOT NULL CHECK (job_type IN ('FULL_SYNC','PRICE_SYNC','STOCK_SYNC','CONNECTION_CHECK')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','retry_wait','success','failed','cancelled')),
    trigger_source TEXT NOT NULL DEFAULT 'manual' CHECK (trigger_source IN ('manual','schedule','api','system')),
    priority INTEGER NOT NULL DEFAULT 100,
    scheduled_at TIMESTAMPTZ,
    run_after TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 10),
    job_timeout_seconds INTEGER NOT NULL DEFAULT 1800,
    locked_by TEXT,
    lease_until TIMESTAMPTZ,
    heartbeat_at TIMESTAMPTZ,
    idempotency_key TEXT NOT NULL UNIQUE,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A supplier may have only one queued/running/retrying job at a time.
CREATE UNIQUE INDEX IF NOT EXISTS uq_sync_jobs_one_active_per_supplier
    ON sync_jobs(supplier_id)
    WHERE status IN ('pending','running','retry_wait');
CREATE INDEX IF NOT EXISTS ix_sync_jobs_ready
    ON sync_jobs(status, run_after, priority, created_at);
CREATE INDEX IF NOT EXISTS ix_sync_jobs_supplier_history
    ON sync_jobs(supplier_id, created_at DESC);

CREATE TABLE IF NOT EXISTS sync_scheduler_state (
    component TEXT PRIMARY KEY,
    instance_id TEXT NOT NULL,
    heartbeat_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
