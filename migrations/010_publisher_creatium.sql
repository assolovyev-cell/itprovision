-- ITProvision 0.7.1-dev audit3 candidate.
-- Publisher schema repair is deliberately fail-closed: DDL can restore structure,
-- but cannot reconstruct business values or historical identifiers that were lost.

-- Refuse to fabricate generated identifiers when an existing table lost its id.
DO $$
BEGIN
  IF to_regclass('public.master_categories') IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM information_schema.columns
       WHERE table_schema='public' AND table_name='master_categories' AND column_name='id') THEN
    RAISE EXCEPTION 'AUDIT010_SAFE_BLOCK: master_categories.id is missing; restore from backup'
      USING ERRCODE = '55000';
  END IF;
  IF to_regclass('public.connector_requests') IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM information_schema.columns
       WHERE table_schema='public' AND table_name='connector_requests' AND column_name='id') THEN
    RAISE EXCEPTION 'AUDIT010_SAFE_BLOCK: connector_requests.id is missing; restore from backup'
      USING ERRCODE = '55000';
  END IF;
  IF to_regclass('public.publisher_settings') IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM information_schema.columns
       WHERE table_schema='public' AND table_name='publisher_settings' AND column_name='id') THEN
    RAISE EXCEPTION 'AUDIT010_SAFE_BLOCK: publisher_settings.id is missing; inspect and restore from backup'
      USING ERRCODE = '55000';
  END IF;
END $$;

-- Phase 1: create missing tables. No secondary indexes are created until all
-- required columns and constraints have been restored below.
CREATE TABLE IF NOT EXISTS master_categories (
  id BIGSERIAL PRIMARY KEY,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  parent_id BIGINT REFERENCES master_categories(id) ON DELETE RESTRICT,
  description TEXT,
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  publish_enabled BOOLEAN NOT NULL DEFAULT FALSE,
  sort_order INTEGER NOT NULL DEFAULT 100,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  CONSTRAINT master_categories_parent_id_check
    CHECK (parent_id IS NULL OR parent_id <> id)
);

CREATE TABLE IF NOT EXISTS master_product_categories (
  master_product_id BIGINT NOT NULL REFERENCES master_products(id) ON DELETE CASCADE,
  category_id BIGINT NOT NULL REFERENCES master_categories(id) ON DELETE RESTRICT,
  assigned_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  assigned_by TEXT NOT NULL DEFAULT 'system',
  PRIMARY KEY (master_product_id, category_id)
);

CREATE TABLE IF NOT EXISTS supplier_category_mappings (
  supplier_id BIGINT NOT NULL,
  supplier_category_external_id TEXT NOT NULL,
  master_category_id BIGINT NOT NULL REFERENCES master_categories(id) ON DELETE RESTRICT,
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_by TEXT NOT NULL DEFAULT 'system',
  PRIMARY KEY (supplier_id, supplier_category_external_id),
  CONSTRAINT supplier_category_mappings_supplier_category_fkey
    FOREIGN KEY (supplier_id, supplier_category_external_id)
    REFERENCES supplier_categories(supplier_id, external_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS publisher_settings (
  id SMALLINT DEFAULT 1,
  enabled BOOLEAN NOT NULL DEFAULT FALSE,
  currency CHAR(3) NOT NULL DEFAULT 'RUB',
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_by TEXT NOT NULL DEFAULT 'system',
  CONSTRAINT publisher_settings_pkey PRIMARY KEY (id),
  CONSTRAINT publisher_settings_id_check CHECK (id = 1)
);

CREATE TABLE IF NOT EXISTS connector_requests (
  id BIGSERIAL PRIMARY KEY,
  dataset TEXT NOT NULL,
  status_code INTEGER NOT NULL,
  row_count INTEGER NOT NULL DEFAULT 0,
  request_bytes INTEGER NOT NULL DEFAULT 0,
  response_bytes INTEGER NOT NULL DEFAULT 0,
  duration_ms NUMERIC(12,3) NOT NULL DEFAULT 0,
  error_code TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Phase 2: restore every non-identity column before any index references it.
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS code TEXT;
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS name TEXT;
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS parent_id BIGINT;
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS description TEXT;
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE;
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS publish_enabled BOOLEAN DEFAULT FALSE;
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS sort_order INTEGER DEFAULT 100;
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now();
ALTER TABLE master_categories ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now();

ALTER TABLE master_product_categories ADD COLUMN IF NOT EXISTS master_product_id BIGINT;
ALTER TABLE master_product_categories ADD COLUMN IF NOT EXISTS category_id BIGINT;
ALTER TABLE master_product_categories ADD COLUMN IF NOT EXISTS assigned_at TIMESTAMPTZ DEFAULT now();
ALTER TABLE master_product_categories ADD COLUMN IF NOT EXISTS assigned_by TEXT DEFAULT 'system';

ALTER TABLE supplier_category_mappings ADD COLUMN IF NOT EXISTS supplier_id BIGINT;
ALTER TABLE supplier_category_mappings ADD COLUMN IF NOT EXISTS supplier_category_external_id TEXT;
ALTER TABLE supplier_category_mappings ADD COLUMN IF NOT EXISTS master_category_id BIGINT;
ALTER TABLE supplier_category_mappings ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE;
ALTER TABLE supplier_category_mappings ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now();
ALTER TABLE supplier_category_mappings ADD COLUMN IF NOT EXISTS updated_by TEXT DEFAULT 'system';

ALTER TABLE publisher_settings ADD COLUMN IF NOT EXISTS enabled BOOLEAN DEFAULT FALSE;
ALTER TABLE publisher_settings ADD COLUMN IF NOT EXISTS currency CHAR(3) DEFAULT 'RUB';
ALTER TABLE publisher_settings ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now();
ALTER TABLE publisher_settings ADD COLUMN IF NOT EXISTS updated_by TEXT DEFAULT 'system';

ALTER TABLE connector_requests ADD COLUMN IF NOT EXISTS dataset TEXT;
ALTER TABLE connector_requests ADD COLUMN IF NOT EXISTS status_code INTEGER;
ALTER TABLE connector_requests ADD COLUMN IF NOT EXISTS row_count INTEGER DEFAULT 0;
ALTER TABLE connector_requests ADD COLUMN IF NOT EXISTS request_bytes INTEGER DEFAULT 0;
ALTER TABLE connector_requests ADD COLUMN IF NOT EXISTS response_bytes INTEGER DEFAULT 0;
ALTER TABLE connector_requests ADD COLUMN IF NOT EXISTS duration_ms NUMERIC(12,3) DEFAULT 0;
ALTER TABLE connector_requests ADD COLUMN IF NOT EXISTS error_code TEXT;
ALTER TABLE connector_requests ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now();

-- Restore defaults independently from nullability. Existing values are preserved.
ALTER TABLE master_categories ALTER COLUMN is_active SET DEFAULT TRUE;
ALTER TABLE master_categories ALTER COLUMN publish_enabled SET DEFAULT FALSE;
ALTER TABLE master_categories ALTER COLUMN sort_order SET DEFAULT 100;
ALTER TABLE master_categories ALTER COLUMN created_at SET DEFAULT now();
ALTER TABLE master_categories ALTER COLUMN updated_at SET DEFAULT now();
ALTER TABLE master_product_categories ALTER COLUMN assigned_at SET DEFAULT now();
ALTER TABLE master_product_categories ALTER COLUMN assigned_by SET DEFAULT 'system';
ALTER TABLE supplier_category_mappings ALTER COLUMN is_active SET DEFAULT TRUE;
ALTER TABLE supplier_category_mappings ALTER COLUMN updated_at SET DEFAULT now();
ALTER TABLE supplier_category_mappings ALTER COLUMN updated_by SET DEFAULT 'system';
ALTER TABLE publisher_settings ALTER COLUMN id SET DEFAULT 1;
ALTER TABLE publisher_settings ALTER COLUMN enabled SET DEFAULT FALSE;
ALTER TABLE publisher_settings ALTER COLUMN currency SET DEFAULT 'RUB';
ALTER TABLE publisher_settings ALTER COLUMN updated_at SET DEFAULT now();
ALTER TABLE publisher_settings ALTER COLUMN updated_by SET DEFAULT 'system';
ALTER TABLE connector_requests ALTER COLUMN row_count SET DEFAULT 0;
ALTER TABLE connector_requests ALTER COLUMN request_bytes SET DEFAULT 0;
ALTER TABLE connector_requests ALTER COLUMN response_bytes SET DEFAULT 0;
ALTER TABLE connector_requests ALTER COLUMN duration_ms SET DEFAULT 0;
ALTER TABLE connector_requests ALTER COLUMN created_at SET DEFAULT now();

-- Phase 3: restore NOT NULL. If a lost mandatory field has existing rows,
-- PostgreSQL raises 23502 and the transaction rolls back instead of inventing data.
ALTER TABLE master_categories ALTER COLUMN code SET NOT NULL;
ALTER TABLE master_categories ALTER COLUMN name SET NOT NULL;
ALTER TABLE master_categories ALTER COLUMN is_active SET NOT NULL;
ALTER TABLE master_categories ALTER COLUMN publish_enabled SET NOT NULL;
ALTER TABLE master_categories ALTER COLUMN sort_order SET NOT NULL;
ALTER TABLE master_categories ALTER COLUMN created_at SET NOT NULL;
ALTER TABLE master_categories ALTER COLUMN updated_at SET NOT NULL;
ALTER TABLE master_product_categories ALTER COLUMN master_product_id SET NOT NULL;
ALTER TABLE master_product_categories ALTER COLUMN category_id SET NOT NULL;
ALTER TABLE master_product_categories ALTER COLUMN assigned_at SET NOT NULL;
ALTER TABLE master_product_categories ALTER COLUMN assigned_by SET NOT NULL;
ALTER TABLE supplier_category_mappings ALTER COLUMN supplier_id SET NOT NULL;
ALTER TABLE supplier_category_mappings ALTER COLUMN supplier_category_external_id SET NOT NULL;
ALTER TABLE supplier_category_mappings ALTER COLUMN master_category_id SET NOT NULL;
ALTER TABLE supplier_category_mappings ALTER COLUMN is_active SET NOT NULL;
ALTER TABLE supplier_category_mappings ALTER COLUMN updated_at SET NOT NULL;
ALTER TABLE supplier_category_mappings ALTER COLUMN updated_by SET NOT NULL;
ALTER TABLE publisher_settings ALTER COLUMN id SET NOT NULL;
ALTER TABLE publisher_settings ALTER COLUMN enabled SET NOT NULL;
ALTER TABLE publisher_settings ALTER COLUMN currency SET NOT NULL;
ALTER TABLE publisher_settings ALTER COLUMN updated_at SET NOT NULL;
ALTER TABLE publisher_settings ALTER COLUMN updated_by SET NOT NULL;
ALTER TABLE connector_requests ALTER COLUMN dataset SET NOT NULL;
ALTER TABLE connector_requests ALTER COLUMN status_code SET NOT NULL;
ALTER TABLE connector_requests ALTER COLUMN row_count SET NOT NULL;
ALTER TABLE connector_requests ALTER COLUMN request_bytes SET NOT NULL;
ALTER TABLE connector_requests ALTER COLUMN response_bytes SET NOT NULL;
ALTER TABLE connector_requests ALTER COLUMN duration_ms SET NOT NULL;
ALTER TABLE connector_requests ALTER COLUMN created_at SET NOT NULL;

-- Phase 4: restore exact constraints. Wrong CHECK definitions are replaced,
-- not accepted merely because their names match.
DO $$
DECLARE d TEXT;
BEGIN
  -- Older 010 drafts created this equivalent CHECK under PostgreSQL's generated
  -- name. Keep one canonical, explicitly named constraint after repair.
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_categories'::regclass
      AND conname='master_categories_check' AND contype='c') THEN
    ALTER TABLE master_categories DROP CONSTRAINT master_categories_check;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_categories'::regclass AND conname='master_categories_pkey') THEN
    ALTER TABLE master_categories ADD CONSTRAINT master_categories_pkey PRIMARY KEY(id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_categories'::regclass AND conname='master_categories_code_key') THEN
    ALTER TABLE master_categories ADD CONSTRAINT master_categories_code_key UNIQUE(code);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_product_categories'::regclass AND conname='master_product_categories_pkey') THEN
    ALTER TABLE master_product_categories ADD CONSTRAINT master_product_categories_pkey PRIMARY KEY(master_product_id,category_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='supplier_category_mappings'::regclass AND conname='supplier_category_mappings_pkey') THEN
    ALTER TABLE supplier_category_mappings ADD CONSTRAINT supplier_category_mappings_pkey PRIMARY KEY(supplier_id,supplier_category_external_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='publisher_settings'::regclass AND conname='publisher_settings_pkey') THEN
    ALTER TABLE publisher_settings ADD CONSTRAINT publisher_settings_pkey PRIMARY KEY(id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='connector_requests'::regclass AND conname='connector_requests_pkey') THEN
    ALTER TABLE connector_requests ADD CONSTRAINT connector_requests_pkey PRIMARY KEY(id);
  END IF;

  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='publisher_settings'::regclass AND conname='publisher_settings_id_check') THEN
    SELECT pg_get_constraintdef(oid) INTO d FROM pg_constraint
      WHERE conrelid='publisher_settings'::regclass AND conname='publisher_settings_id_check';
    IF regexp_replace(lower(d), '[[:space:]()]', '', 'g') <> 'checkid=1' THEN
      ALTER TABLE publisher_settings DROP CONSTRAINT publisher_settings_id_check;
    END IF;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='publisher_settings'::regclass AND conname='publisher_settings_id_check') THEN
    ALTER TABLE publisher_settings ADD CONSTRAINT publisher_settings_id_check CHECK(id=1);
  END IF;

  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_categories'::regclass AND conname='master_categories_parent_id_check') THEN
    SELECT pg_get_constraintdef(oid) INTO d FROM pg_constraint
      WHERE conrelid='master_categories'::regclass AND conname='master_categories_parent_id_check';
    IF regexp_replace(lower(d), '[[:space:]()]', '', 'g') <> 'checkparent_idisnullorparent_id<>id' THEN
      ALTER TABLE master_categories DROP CONSTRAINT master_categories_parent_id_check;
    END IF;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_categories'::regclass AND conname='master_categories_parent_id_check') THEN
    ALTER TABLE master_categories ADD CONSTRAINT master_categories_parent_id_check
      CHECK(parent_id IS NULL OR parent_id <> id);
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_categories'::regclass AND conname='master_categories_parent_id_fkey') THEN
    ALTER TABLE master_categories ADD CONSTRAINT master_categories_parent_id_fkey
      FOREIGN KEY(parent_id) REFERENCES master_categories(id) ON DELETE RESTRICT;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_product_categories'::regclass AND conname='master_product_categories_master_product_id_fkey') THEN
    ALTER TABLE master_product_categories ADD CONSTRAINT master_product_categories_master_product_id_fkey
      FOREIGN KEY(master_product_id) REFERENCES master_products(id) ON DELETE CASCADE;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='master_product_categories'::regclass AND conname='master_product_categories_category_id_fkey') THEN
    ALTER TABLE master_product_categories ADD CONSTRAINT master_product_categories_category_id_fkey
      FOREIGN KEY(category_id) REFERENCES master_categories(id) ON DELETE RESTRICT;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='supplier_category_mappings'::regclass AND conname='supplier_category_mappings_master_category_id_fkey') THEN
    ALTER TABLE supplier_category_mappings ADD CONSTRAINT supplier_category_mappings_master_category_id_fkey
      FOREIGN KEY(master_category_id) REFERENCES master_categories(id) ON DELETE RESTRICT;
  END IF;
  -- PostgreSQL truncates the former autogenerated 73-character name to 63
  -- bytes. Rename that legacy constraint to a stable, explicitly short name.
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='supplier_category_mappings'::regclass
      AND conname='supplier_category_mappings_supplier_id_supplier_category_extern')
     AND NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='supplier_category_mappings'::regclass
      AND conname='supplier_category_mappings_supplier_category_fkey') THEN
    ALTER TABLE supplier_category_mappings RENAME CONSTRAINT
      supplier_category_mappings_supplier_id_supplier_category_extern
      TO supplier_category_mappings_supplier_category_fkey;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='supplier_category_mappings'::regclass
      AND conname='supplier_category_mappings_supplier_category_fkey') THEN
    ALTER TABLE supplier_category_mappings ADD CONSTRAINT supplier_category_mappings_supplier_category_fkey
      FOREIGN KEY(supplier_id,supplier_category_external_id)
      REFERENCES supplier_categories(supplier_id,external_id) ON DELETE CASCADE;
  END IF;
END $$;

-- The publisher singleton row is inserted only after its PK is known to exist.
INSERT INTO publisher_settings(id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- Remove same-named secondary indexes if their definitions drifted. These
-- are non-constraint indexes owned by this migration; they are recreated below.
DO $$
DECLARE d TEXT;
BEGIN
  SELECT indexdef INTO d FROM pg_indexes WHERE schemaname='public' AND indexname='ix_master_categories_parent';
  IF d IS NOT NULL AND regexp_replace(lower(d), '[[:space:]"()]', '', 'g') <>
    'createindexix_master_categories_parentonpublic.master_categoriesusingbtreeparent_id,sort_order,name' THEN
    DROP INDEX public.ix_master_categories_parent;
  END IF;
  SELECT indexdef INTO d FROM pg_indexes WHERE schemaname='public' AND indexname='ix_master_categories_publish';
  IF d IS NOT NULL AND regexp_replace(lower(d), '[[:space:]"()]', '', 'g') <>
    'createindexix_master_categories_publishonpublic.master_categoriesusingbtreepublish_enabled,is_active' THEN
    DROP INDEX public.ix_master_categories_publish;
  END IF;
  SELECT indexdef INTO d FROM pg_indexes WHERE schemaname='public' AND indexname='ix_master_product_categories_category';
  IF d IS NOT NULL AND regexp_replace(lower(d), '[[:space:]"()]', '', 'g') <>
    'createindexix_master_product_categories_categoryonpublic.master_product_categoriesusingbtreecategory_id,master_product_id' THEN
    DROP INDEX public.ix_master_product_categories_category;
  END IF;
  SELECT indexdef INTO d FROM pg_indexes WHERE schemaname='public' AND indexname='ix_supplier_category_mappings_master';
  IF d IS NOT NULL AND regexp_replace(lower(d), '[[:space:]"()]', '', 'g') <>
    'createindexix_supplier_category_mappings_masteronpublic.supplier_category_mappingsusingbtreemaster_category_id,is_active' THEN
    DROP INDEX public.ix_supplier_category_mappings_master;
  END IF;
  SELECT indexdef INTO d FROM pg_indexes WHERE schemaname='public' AND indexname='ix_connector_requests_created';
  IF d IS NOT NULL AND regexp_replace(lower(d), '[[:space:]"()]', '', 'g') <>
    'createindexix_connector_requests_createdonpublic.connector_requestsusingbtreecreated_atdesc' THEN
    DROP INDEX public.ix_connector_requests_created;
  END IF;
  SELECT indexdef INTO d FROM pg_indexes WHERE schemaname='public' AND indexname='ix_connector_requests_dataset';
  IF d IS NOT NULL AND regexp_replace(lower(d), '[[:space:]"()]', '', 'g') <>
    'createindexix_connector_requests_datasetonpublic.connector_requestsusingbtreedataset,created_atdesc' THEN
    DROP INDEX public.ix_connector_requests_dataset;
  END IF;
END $$;

-- Phase 5: create secondary indexes last, after all indexed columns exist.
CREATE INDEX IF NOT EXISTS ix_master_categories_parent
  ON master_categories(parent_id, sort_order, name);
CREATE INDEX IF NOT EXISTS ix_master_categories_publish
  ON master_categories(publish_enabled, is_active);
CREATE INDEX IF NOT EXISTS ix_master_product_categories_category
  ON master_product_categories(category_id, master_product_id);
CREATE INDEX IF NOT EXISTS ix_supplier_category_mappings_master
  ON supplier_category_mappings(master_category_id, is_active);
CREATE INDEX IF NOT EXISTS ix_connector_requests_created
  ON connector_requests(created_at DESC);
CREATE INDEX IF NOT EXISTS ix_connector_requests_dataset
  ON connector_requests(dataset, created_at DESC);
