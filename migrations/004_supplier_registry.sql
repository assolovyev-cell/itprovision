-- ITProvision 0.6.1: supplier registry and per-supplier connection/schedule settings.
ALTER TABLE suppliers
  ADD COLUMN IF NOT EXISTS operational_status TEXT NOT NULL DEFAULT 'active'
    CHECK (operational_status IN ('active','disabled','error','blocked'));

UPDATE suppliers SET operational_status='disabled' WHERE is_active=FALSE AND operational_status='active';

CREATE TABLE IF NOT EXISTS supplier_connections (
  supplier_id BIGINT PRIMARY KEY REFERENCES suppliers(id) ON DELETE CASCADE,
  base_url TEXT,
  auth_type TEXT NOT NULL DEFAULT 'none'
    CHECK (auth_type IN ('none','api_key','bearer','basic')),
  secret_ref TEXT,
  timeout_seconds INTEGER NOT NULL DEFAULT 30 CHECK (timeout_seconds BETWEEN 1 AND 600),
  verify_tls BOOLEAN NOT NULL DEFAULT TRUE,
  extra_config JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (auth_type = 'none' OR secret_ref IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS supplier_sync_settings (
  supplier_id BIGINT PRIMARY KEY REFERENCES suppliers(id) ON DELETE CASCADE,
  schedule_mode TEXT NOT NULL DEFAULT 'MANUAL'
    CHECK (schedule_mode IN ('INTERVAL','CRON','MANUAL')),
  interval_minutes INTEGER,
  cron_expression TEXT,
  timezone TEXT NOT NULL DEFAULT 'UTC',
  next_run_at TIMESTAMPTZ,
  last_scheduled_at TIMESTAMPTZ,
  max_parallel_jobs SMALLINT NOT NULL DEFAULT 1 CHECK (max_parallel_jobs = 1),
  job_timeout_seconds INTEGER NOT NULL DEFAULT 1800 CHECK (job_timeout_seconds BETWEEN 30 AND 86400),
  max_attempts SMALLINT NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 10),
  retry_backoff_seconds INTEGER NOT NULL DEFAULT 30 CHECK (retry_backoff_seconds BETWEEN 1 AND 3600),
  enabled BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (
    (schedule_mode = 'MANUAL' AND interval_minutes IS NULL AND cron_expression IS NULL)
    OR (schedule_mode = 'INTERVAL' AND interval_minutes IS NOT NULL AND interval_minutes BETWEEN 5 AND 10080 AND cron_expression IS NULL)
    OR (schedule_mode = 'CRON' AND cron_expression IS NOT NULL AND length(trim(cron_expression)) > 0 AND interval_minutes IS NULL)
  )
);

CREATE INDEX IF NOT EXISTS ix_supplier_sync_settings_due
  ON supplier_sync_settings(enabled, next_run_at)
  WHERE enabled = TRUE AND schedule_mode <> 'MANUAL';
CREATE INDEX IF NOT EXISTS ix_suppliers_operational_status
  ON suppliers(operational_status, is_active);

-- Keep a default manual schedule row for suppliers created by legacy importer paths.
CREATE OR REPLACE FUNCTION itprovision_create_supplier_sync_settings()
RETURNS TRIGGER AS $$
BEGIN
  INSERT INTO supplier_sync_settings(supplier_id) VALUES (NEW.id)
  ON CONFLICT (supplier_id) DO NOTHING;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_supplier_sync_settings_default ON suppliers;
CREATE TRIGGER trg_supplier_sync_settings_default
AFTER INSERT ON suppliers
FOR EACH ROW EXECUTE FUNCTION itprovision_create_supplier_sync_settings();

INSERT INTO supplier_sync_settings(supplier_id)
SELECT id FROM suppliers ON CONFLICT (supplier_id) DO NOTHING;
