-- ITProvision 0.6.3: correlate supplier import runs with queue jobs.
ALTER TABLE supplier_sync_runs
  ADD COLUMN IF NOT EXISTS sync_job_id UUID REFERENCES sync_jobs(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_supplier_sync_runs_sync_job
  ON supplier_sync_runs(sync_job_id) WHERE sync_job_id IS NOT NULL;
