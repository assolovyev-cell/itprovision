-- Проект для ревью после 011–013. Вне Migration Runner.
-- Кандидат не предоставляет прав записи и не удостоверяет исторические строки.
BEGIN;

CREATE TABLE fx.fx_procurement_receipts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    supplier_id bigint NOT NULL REFERENCES public.suppliers(id),
    offer_id bigint NOT NULL REFERENCES public.supplier_offers(id),
    price_type text NOT NULL CHECK (price_type IN ('order', 'price_list')),
    sync_run_id bigint REFERENCES public.supplier_sync_runs(id),
    import_id bigint REFERENCES public.price_file_imports(id),
    history_id bigint NOT NULL UNIQUE REFERENCES public.supplier_price_history(id),
    original_amount numeric NOT NULL CHECK (
        original_amount > 0 AND original_amount < 100000000000000::numeric
        AND scale(original_amount) <= 60
    ),
    original_currency char(3) NOT NULL REFERENCES fx.currencies(code),
    observed_at timestamptz NOT NULL CHECK (isfinite(observed_at)),
    source_snapshot_digest fx.digest NOT NULL,
    source_digest fx.digest NOT NULL,
    profile_version_id bigint,
    exposure_kind text NOT NULL CHECK (exposure_kind IN ('PURE_RUB', 'FX_DEPENDENT', 'UNKNOWN')),
    generation bigint NOT NULL CHECK (generation >= 0),
    FOREIGN KEY (profile_version_id, supplier_id, original_currency)
        REFERENCES fx.supplier_fx_profile_versions(id, supplier_id, currency),
    CHECK (num_nonnulls(sync_run_id, import_id) = 1),
    CHECK (exposure_kind <> 'PURE_RUB' OR (original_currency = 'RUB' AND profile_version_id IS NOT NULL)),
    UNIQUE (offer_id, price_type, generation),
    UNIQUE (offer_id, price_type, source_snapshot_digest, source_digest)
);

CREATE FUNCTION fx.reject_procurement_receipt_mutation()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    RAISE EXCEPTION 'procurement receipt is immutable' USING ERRCODE = '55000';
END;
$$;

CREATE TRIGGER fx_procurement_receipts_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON fx.fx_procurement_receipts
FOR EACH STATEMENT EXECUTE FUNCTION fx.reject_procurement_receipt_mutation();

REVOKE ALL ON fx.fx_procurement_receipts FROM PUBLIC;
REVOKE ALL ON SEQUENCE fx.fx_procurement_receipts_id_seq FROM PUBLIC;
REVOKE ALL ON FUNCTION fx.reject_procurement_receipt_mutation() FROM PUBLIC;

-- Dry-run default: применение требует отдельного решения G4.
ROLLBACK;
