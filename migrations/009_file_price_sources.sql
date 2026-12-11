-- ITProvision 0.7.0: file price sources - import journal and currency rate cache.
CREATE TABLE IF NOT EXISTS price_file_imports (
  id BIGSERIAL PRIMARY KEY,
  supplier_id BIGINT REFERENCES suppliers(id) ON DELETE CASCADE,
  profile_code TEXT NOT NULL,
  file_name TEXT NOT NULL,
  file_sha256 TEXT,
  file_size BIGINT,
  rows_total INTEGER NOT NULL DEFAULT 0,
  rows_used INTEGER NOT NULL DEFAULT 0,
  rows_skipped INTEGER NOT NULL DEFAULT 0,
  prices_converted INTEGER NOT NULL DEFAULT 0,
  rates JSONB NOT NULL DEFAULT '{}'::jsonb,
  report JSONB NOT NULL DEFAULT '{}'::jsonb,
  status TEXT NOT NULL DEFAULT 'success'
    CHECK (status IN ('success','partial','failed')),
  error TEXT,
  parsed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_price_file_imports_supplier ON price_file_imports(supplier_id, parsed_at DESC);

CREATE TABLE IF NOT EXISTS currency_rates (
  currency CHAR(3) NOT NULL,
  rate NUMERIC(20,10) NOT NULL CHECK (rate > 0),
  source TEXT NOT NULL,
  as_of DATE NOT NULL,
  fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (currency, as_of, source)
);