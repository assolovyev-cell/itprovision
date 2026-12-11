ALTER TABLE supplier_products ADD COLUMN IF NOT EXISTS gtin TEXT;
ALTER TABLE master_products ADD COLUMN IF NOT EXISTS normalized_gtin TEXT;
ALTER TABLE master_products ADD COLUMN IF NOT EXISTS normalized_brand TEXT;
ALTER TABLE master_products ADD COLUMN IF NOT EXISTS normalized_model TEXT;
ALTER TABLE master_products ADD COLUMN IF NOT EXISTS normalized_mpn TEXT;

CREATE INDEX IF NOT EXISTS ix_master_products_normalized_gtin ON master_products(normalized_gtin) WHERE normalized_gtin IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_master_products_normalized_mpn ON master_products(normalized_mpn) WHERE normalized_mpn IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_master_products_normalized_brand_model ON master_products(normalized_brand, normalized_model);

CREATE TABLE IF NOT EXISTS product_match_decisions (
  id BIGSERIAL PRIMARY KEY,
  supplier_product_id BIGINT NOT NULL UNIQUE REFERENCES supplier_products(id) ON DELETE CASCADE,
  master_product_id BIGINT REFERENCES master_products(id) ON DELETE SET NULL,
  status TEXT NOT NULL CHECK (status IN ('new_master','auto_matched','review','manual','unmatched')),
  confidence NUMERIC(6,5) NOT NULL DEFAULT 0 CHECK (confidence BETWEEN 0 AND 1),
  method TEXT NOT NULL,
  features JSONB NOT NULL DEFAULT '{}'::jsonb,
  algorithm_version TEXT NOT NULL,
  explanation TEXT NOT NULL,
  decided_by TEXT NOT NULL DEFAULT 'system',
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_product_match_decisions_status ON product_match_decisions(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS ix_product_match_decisions_master ON product_match_decisions(master_product_id);

CREATE TABLE IF NOT EXISTS product_match_events (
  id BIGSERIAL PRIMARY KEY,
  supplier_product_id BIGINT NOT NULL REFERENCES supplier_products(id) ON DELETE CASCADE,
  master_product_id BIGINT REFERENCES master_products(id) ON DELETE SET NULL,
  event_type TEXT NOT NULL,
  status TEXT NOT NULL,
  confidence NUMERIC(6,5) NOT NULL DEFAULT 0,
  method TEXT NOT NULL,
  features JSONB NOT NULL DEFAULT '{}'::jsonb,
  explanation TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT 'system',
  algorithm_version TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_product_match_events_product_time ON product_match_events(supplier_product_id, created_at DESC);
