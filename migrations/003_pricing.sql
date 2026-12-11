-- ITProvision 0.5.0: supplier selection and hierarchical retail pricing.
ALTER TABLE suppliers ADD COLUMN IF NOT EXISTS reliability_score NUMERIC(6,5) NOT NULL DEFAULT 0.50000 CHECK (reliability_score BETWEEN 0 AND 1);
ALTER TABLE suppliers ADD COLUMN IF NOT EXISTS priority INTEGER NOT NULL DEFAULT 100;
ALTER TABLE supplier_offers ADD COLUMN IF NOT EXISTS lead_time_days NUMERIC(8,2) CHECK (lead_time_days IS NULL OR lead_time_days >= 0);

CREATE TABLE IF NOT EXISTS pricing_rules (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  scope_type TEXT NOT NULL CHECK (scope_type IN ('global','supplier','category','brand','product')),
  scope_key TEXT NOT NULL,
  currency CHAR(3),
  markup_percent NUMERIC(10,5),
  fixed_markup NUMERIC(20,6),
  min_margin_percent NUMERIC(10,5),
  rounding_mode TEXT NOT NULL DEFAULT 'ceil' CHECK (rounding_mode IN ('ceil','nearest','floor')),
  rounding_step NUMERIC(20,6) NOT NULL DEFAULT 1 CHECK (rounding_step > 0),
  min_price NUMERIC(20,6),
  max_price NUMERIC(20,6),
  priority INTEGER NOT NULL DEFAULT 100,
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  valid_from TIMESTAMPTZ,
  valid_until TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CHECK (markup_percent IS NULL OR markup_percent >= 0),
  CHECK (fixed_markup IS NULL OR fixed_markup >= 0),
  CHECK (min_margin_percent IS NULL OR (min_margin_percent >= 0 AND min_margin_percent < 100)),
  CHECK (min_price IS NULL OR min_price >= 0),
  CHECK (max_price IS NULL OR max_price >= 0),
  CHECK (min_price IS NULL OR max_price IS NULL OR min_price <= max_price)
);
CREATE INDEX IF NOT EXISTS ix_pricing_rules_lookup ON pricing_rules(scope_type,scope_key,is_active,priority);

CREATE TABLE IF NOT EXISTS master_product_prices (
  id BIGSERIAL PRIMARY KEY,
  master_product_id BIGINT NOT NULL REFERENCES master_products(id) ON DELETE CASCADE,
  currency CHAR(3) NOT NULL,
  retail_price NUMERIC(20,6) NOT NULL CHECK (retail_price > 0),
  status TEXT NOT NULL CHECK (status IN ('active','needs_update')),
  selected_offer_id BIGINT REFERENCES supplier_offers(id) ON DELETE SET NULL,
  selected_supplier_id BIGINT REFERENCES suppliers(id) ON DELETE SET NULL,
  calculation_id BIGINT,
  calculated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(master_product_id,currency)
);
CREATE TABLE IF NOT EXISTS pricing_calculations (
  id BIGSERIAL PRIMARY KEY,
  master_product_id BIGINT NOT NULL REFERENCES master_products(id) ON DELETE CASCADE,
  currency CHAR(3) NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('calculated','needs_update','skipped')),
  selected_offer_id BIGINT REFERENCES supplier_offers(id) ON DELETE SET NULL,
  selected_supplier_id BIGINT REFERENCES suppliers(id) ON DELETE SET NULL,
  procurement_price NUMERIC(20,6),
  retail_price NUMERIC(20,6),
  rule_id BIGINT REFERENCES pricing_rules(id) ON DELETE SET NULL,
  score NUMERIC(8,5),
  score_breakdown JSONB NOT NULL DEFAULT '{}'::jsonb,
  explanation JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_pricing_calculations_product_time ON pricing_calculations(master_product_id,created_at DESC);
CREATE TABLE IF NOT EXISTS master_product_price_history (
  id BIGSERIAL PRIMARY KEY,
  master_product_id BIGINT NOT NULL REFERENCES master_products(id) ON DELETE CASCADE,
  currency CHAR(3) NOT NULL,
  retail_price NUMERIC(20,6) NOT NULL,
  status TEXT NOT NULL,
  calculation_id BIGINT REFERENCES pricing_calculations(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_master_price_history_product_time ON master_product_price_history(master_product_id,created_at DESC);
