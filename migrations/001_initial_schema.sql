CREATE TABLE IF NOT EXISTS suppliers (
  id BIGSERIAL PRIMARY KEY,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  adapter_code TEXT NOT NULL,
  environment TEXT NOT NULL DEFAULT 'test' CHECK (environment IN ('test','production')),
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  config JSONB NOT NULL DEFAULT '{}'::jsonb,
  freshness_policy JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS supplier_categories (
  id BIGSERIAL PRIMARY KEY,
  supplier_id BIGINT NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
  external_id TEXT NOT NULL,
  parent_external_id TEXT,
  name TEXT NOT NULL,
  path JSONB NOT NULL DEFAULT '[]'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (supplier_id, external_id),
  FOREIGN KEY (supplier_id, parent_external_id)
    REFERENCES supplier_categories(supplier_id, external_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE IF NOT EXISTS master_products (
  id BIGSERIAL PRIMARY KEY,
  gtin TEXT,
  brand TEXT,
  model TEXT,
  mpn TEXT,
  canonical_name TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_master_products_gtin ON master_products(gtin) WHERE gtin IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_master_products_brand_model ON master_products(brand, model);
CREATE TABLE IF NOT EXISTS supplier_products (
  id BIGSERIAL PRIMARY KEY,
  supplier_id BIGINT NOT NULL REFERENCES suppliers(id) ON DELETE CASCADE,
  master_product_id BIGINT REFERENCES master_products(id) ON DELETE SET NULL,
  external_id TEXT NOT NULL,
  mpn TEXT, brand TEXT, name TEXT, localized_name TEXT, product_name TEXT,
  category_external_id TEXT,
  condition TEXT, warranty TEXT, vat_percent NUMERIC(8,3), country_code TEXT,
  catalog_path JSONB NOT NULL DEFAULT '[]'::jsonb,
  weight_kg NUMERIC(16,6), width_m NUMERIC(16,6), height_m NUMERIC(16,6),
  depth_m NUMERIC(16,6), volume_m3 NUMERIC(18,9), units TEXT,
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  source_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (supplier_id, external_id),
  FOREIGN KEY (supplier_id, category_external_id)
    REFERENCES supplier_categories(supplier_id, external_id) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_supplier_products_master ON supplier_products(master_product_id);
CREATE TABLE IF NOT EXISTS supplier_offers (
  id BIGSERIAL PRIMARY KEY,
  supplier_product_id BIGINT NOT NULL REFERENCES supplier_products(id) ON DELETE CASCADE,
  shipment_city TEXT NOT NULL,
  available_for_order BOOLEAN,
  min_order_quantity NUMERIC(18,6),
  multiplicity NUMERIC(18,6),
  must_keep_rrc BOOLEAN,
  discount_b2b NUMERIC(12,5),
  last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (supplier_product_id, shipment_city)
);
CREATE TABLE IF NOT EXISTS supplier_offer_prices (
  id BIGSERIAL PRIMARY KEY,
  offer_id BIGINT NOT NULL REFERENCES supplier_offers(id) ON DELETE CASCADE,
  price_type TEXT NOT NULL,
  amount NUMERIC(20,6),
  currency CHAR(3),
  observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (offer_id, price_type),
  CHECK (amount IS NULL OR amount >= 0)
);
CREATE TABLE IF NOT EXISTS supplier_price_history (
  id BIGSERIAL PRIMARY KEY,
  offer_id BIGINT NOT NULL REFERENCES supplier_offers(id) ON DELETE CASCADE,
  price_type TEXT NOT NULL,
  amount NUMERIC(20,6),
  currency CHAR(3),
  observed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_supplier_price_history_offer_time ON supplier_price_history(offer_id, observed_at DESC);
CREATE TABLE IF NOT EXISTS supplier_offer_stocks (
  id BIGSERIAL PRIMARY KEY,
  offer_id BIGINT NOT NULL REFERENCES supplier_offers(id) ON DELETE CASCADE,
  location_id TEXT NOT NULL DEFAULT '',
  location_type TEXT,
  description TEXT,
  quantity NUMERIC(20,6),
  quantity_is_lower_bound BOOLEAN NOT NULL DEFAULT FALSE,
  can_reserve BOOLEAN,
  departure_date TEXT, arrival_date TEXT, delivery_date TEXT,
  observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (offer_id, location_id),
  CHECK (quantity IS NULL OR quantity >= 0)
);
CREATE TABLE IF NOT EXISTS supplier_stock_history (
  id BIGSERIAL PRIMARY KEY,
  offer_id BIGINT NOT NULL REFERENCES supplier_offers(id) ON DELETE CASCADE,
  location_id TEXT NOT NULL DEFAULT '',
  quantity NUMERIC(20,6),
  quantity_is_lower_bound BOOLEAN NOT NULL DEFAULT FALSE,
  can_reserve BOOLEAN,
  observed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_supplier_stock_history_offer_time ON supplier_stock_history(offer_id, observed_at DESC);
CREATE TABLE IF NOT EXISTS supplier_product_content (
  id BIGSERIAL PRIMARY KEY,
  supplier_product_id BIGINT NOT NULL REFERENCES supplier_products(id) ON DELETE CASCADE,
  properties JSONB NOT NULL DEFAULT '[]'::jsonb,
  image_urls JSONB NOT NULL DEFAULT '[]'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (supplier_product_id)
);
CREATE TABLE IF NOT EXISTS supplier_sync_runs (
  id BIGSERIAL PRIMARY KEY,
  supplier_id BIGINT NOT NULL REFERENCES suppliers(id),
  status TEXT NOT NULL CHECK (status IN ('running','success','failed')),
  started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ,
  categories_count INTEGER NOT NULL DEFAULT 0,
  products_count INTEGER NOT NULL DEFAULT 0,
  offers_count INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  is_complete BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS ix_supplier_sync_runs_supplier_time ON supplier_sync_runs(supplier_id, started_at DESC);
