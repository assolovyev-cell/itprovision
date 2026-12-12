-- CANDIDATE ONLY: installed by the isolated harness after pinned 011–013.
-- Caller owns the transaction. Roles are created by the disposable fixture.
CREATE TABLE fx.fx_direct_rub_admissions (
    offer_id bigint PRIMARY KEY REFERENCES public.supplier_offers(id),
    supplier_id bigint NOT NULL REFERENCES public.suppliers(id),
    source_code text NOT NULL CHECK (source_code ~ '^[A-Za-z0-9._-]{1,80}$')
);

CREATE TABLE fx.fx_procurement_receipts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    offer_id bigint NOT NULL REFERENCES public.supplier_offers(id),
    supplier_id bigint NOT NULL REFERENCES public.suppliers(id),
    price_type text NOT NULL CHECK (price_type IN ('order', 'price_list')),
    source_code text NOT NULL,
    snapshot_key text NOT NULL,
    row_key text NOT NULL,
    raw_amount numeric NOT NULL CHECK (raw_amount > 0 AND raw_amount < 100000000000000 AND scale(raw_amount)<=60),
    original_currency char(3) NOT NULL DEFAULT 'RUB' CHECK (original_currency='RUB'),
    observed_at timestamptz NOT NULL CHECK (isfinite(observed_at)),
    payload_digest fx.digest NOT NULL,
    profile_version_id bigint NOT NULL,
    sync_run_id bigint NOT NULL UNIQUE REFERENCES public.supplier_sync_runs(id),
    history_id bigint NOT NULL UNIQUE REFERENCES public.supplier_price_history(id),
    procurement_snapshot_id bigint NOT NULL UNIQUE,
    generation bigint NOT NULL CHECK (generation>0),
    FOREIGN KEY (profile_version_id,supplier_id,original_currency)
        REFERENCES fx.supplier_fx_profile_versions(id,supplier_id,currency),
    FOREIGN KEY (procurement_snapshot_id,offer_id,supplier_id)
        REFERENCES fx.fx_procurement_snapshots(id,offer_id,supplier_id),
    UNIQUE (offer_id,price_type,generation),
    UNIQUE (supplier_id,source_code,snapshot_key,row_key)
);

CREATE FUNCTION fx.reject_receipt_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    RAISE EXCEPTION 'immutable procurement receipt' USING ERRCODE='55000';
END;
$$;
CREATE TRIGGER fx_receipt_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON fx.fx_procurement_receipts FOR EACH STATEMENT EXECUTE FUNCTION fx.reject_receipt_mutation();

CREATE FUNCTION fx.write_direct_rub(
    p_offer bigint, p_type text, p_source text, p_snapshot text, p_row text, p_amount text,
    p_observed timestamptz, p_profile bigint, p_expected_generation bigint
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    supplier bigint;
    raw numeric;
    rounded_cents numeric;
    rub numeric;
    fingerprint text;
    generation_now bigint;
    previous fx.fx_procurement_receipts%ROWTYPE;
    run_id bigint;
    hist_id bigint;
    price_id bigint;
    proof_id bigint;
    receipt_id bigint;
    received timestamptz := statement_timestamp();
BEGIN
    IF p_type IS NULL OR p_type NOT IN ('order','price_list')
       OR p_source IS NULL OR p_source !~ '^[A-Za-z0-9._-]{1,80}$'
       OR p_snapshot IS NULL OR p_snapshot !~ '^[A-Za-z0-9._:-]{1,160}$'
       OR p_row IS NULL OR p_row !~ '^[A-Za-z0-9._:-]{1,160}$'
       OR p_amount IS NULL OR p_amount !~ '^[0-9]{1,14}([.][0-9]{1,60})?$'
       OR p_observed IS NULL OR NOT isfinite(p_observed) OR p_observed>received
       OR p_expected_generation IS NULL OR p_expected_generation<0
       OR p_profile IS NULL THEN
        RAISE EXCEPTION 'invalid procurement input' USING ERRCODE='22023';
    END IF;
    raw := p_amount::numeric;
    IF raw<=0 THEN
        RAISE EXCEPTION 'invalid procurement amount' USING ERRCODE='22023';
    END IF;

    SELECT sp.supplier_id INTO STRICT supplier
      FROM public.supplier_offers o
      JOIN public.supplier_products sp ON sp.id=o.supplier_product_id
      JOIN public.suppliers s ON s.id=sp.supplier_id
      JOIN fx.fx_direct_rub_admissions a ON a.offer_id=o.id AND a.supplier_id=s.id AND a.source_code=p_source
     WHERE o.id=p_offer AND sp.is_active AND s.is_active AND s.reliability_score>0
       AND o.available_for_order IS DISTINCT FROM false
     FOR UPDATE OF o FOR SHARE OF sp,s,a;

    fingerprint := encode(sha256(convert_to(jsonb_build_array(
       supplier,p_offer,p_type,p_source,p_snapshot,p_row,trim_scale(raw)::text,
       to_char(p_observed AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US'),p_profile
    )::text,'UTF8')),'hex');

    SELECT * INTO previous FROM fx.fx_procurement_receipts
     WHERE supplier_id=supplier AND source_code=p_source AND snapshot_key=p_snapshot AND row_key=p_row;
    IF FOUND THEN
        IF previous.payload_digest<>fingerprint THEN
            RAISE EXCEPTION 'source identity conflict' USING ERRCODE='23505';
        END IF;
        RETURN previous.id;
    END IF;

    PERFORM 1 FROM fx.supplier_fx_profiles f
      JOIN fx.supplier_fx_profile_current c ON c.profile_id=f.id
      JOIN fx.supplier_fx_profile_versions v ON v.id=c.version_id
     WHERE f.enabled AND f.supplier_id=supplier AND f.currency='RUB'
       AND v.id=p_profile AND v.formula_type='IDENTITY' AND v.exposure_kind='PURE_RUB'
       AND v.effective_from<=p_observed AND p_observed>received-make_interval(secs=>v.ttl_seconds)
     FOR SHARE OF f,c,v;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'current PURE_RUB profile required' USING ERRCODE='22023';
    END IF;

    SELECT c.generation INTO generation_now FROM fx.fx_offer_price_current c
     WHERE c.offer_id=p_offer AND c.price_type=p_type FOR UPDATE;
    generation_now := coalesce(generation_now,0);
    IF generation_now<>p_expected_generation THEN
        RAISE EXCEPTION 'stale procurement generation' USING ERRCODE='40001';
    END IF;

    -- Код округления для расчётной RUB-стоимости, raw сохраняется отдельно.
    rounded_cents := trunc(raw*100);
    IF raw*100-rounded_cents>0.5 OR
       (raw*100-rounded_cents=0.5 AND mod(rounded_cents,2)=1) THEN
        rounded_cents := rounded_cents+1;
    END IF;
    rub := rounded_cents/100;
    IF rub<=0 OR round(raw,6)>=100000000000000 THEN
        RAISE EXCEPTION 'amount cannot be represented in target' USING ERRCODE='22003';
    END IF;

    INSERT INTO public.supplier_sync_runs(supplier_id,status,started_at,finished_at,is_complete,offers_count)
    VALUES (supplier,'success',received,received,true,1) RETURNING id INTO run_id;
    INSERT INTO public.supplier_offer_prices(offer_id,price_type,amount,currency,observed_at)
    VALUES (p_offer,p_type,raw,'RUB',p_observed)
    ON CONFLICT(offer_id,price_type) DO UPDATE SET amount=excluded.amount,currency=excluded.currency,
        observed_at=excluded.observed_at WHERE supplier_offer_prices.observed_at<excluded.observed_at
    RETURNING id INTO price_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'observation does not advance source time' USING ERRCODE='22023';
    END IF;
    INSERT INTO public.supplier_price_history(offer_id,price_type,amount,currency,observed_at)
    VALUES (p_offer,p_type,raw,'RUB',p_observed) RETURNING id INTO hist_id;
    INSERT INTO fx.fx_procurement_snapshots(offer_id,supplier_id,price_type,original_currency,
        normalized_rub,proof_status,exposure_kind,sync_run_id,history_id,observed_at,source_digest,evidence_digest)
    VALUES (p_offer,supplier,p_type,'RUB',rub,'UNKNOWN','PURE_RUB',run_id,hist_id,p_observed,fingerprint,fingerprint)
    RETURNING id INTO proof_id;
    INSERT INTO fx.fx_procurement_receipts(offer_id,supplier_id,price_type,source_code,snapshot_key,row_key,
        raw_amount,observed_at,payload_digest,profile_version_id,sync_run_id,history_id,procurement_snapshot_id,generation)
    VALUES(p_offer,supplier,p_type,p_source,p_snapshot,p_row,raw,p_observed,fingerprint,p_profile,run_id,hist_id,proof_id,generation_now+1)
    RETURNING id INTO receipt_id;
    INSERT INTO fx.fx_offer_price_current(offer_id,price_type,legacy_price_id,procurement_snapshot_id,generation,state)
    VALUES(p_offer,p_type,price_id,proof_id,generation_now+1,'UNKNOWN')
    ON CONFLICT(offer_id,price_type) DO UPDATE SET legacy_price_id=excluded.legacy_price_id,
        procurement_snapshot_id=excluded.procurement_snapshot_id,generation=excluded.generation,state='UNKNOWN';
    RETURN receipt_id;
END;
$$;

REVOKE ALL ON fx.fx_direct_rub_admissions, fx.fx_procurement_receipts FROM PUBLIC;
REVOKE ALL ON FUNCTION fx.reject_receipt_mutation() FROM PUBLIC;
REVOKE ALL ON FUNCTION fx.write_direct_rub(bigint,text,text,text,text,text,timestamptz,bigint,bigint) FROM PUBLIC;
REVOKE ALL ON SEQUENCE fx.fx_procurement_receipts_id_seq FROM PUBLIC;
GRANT USAGE ON SCHEMA fx TO fx_proof_writer, fx_proof_reader;
GRANT EXECUTE ON FUNCTION fx.write_direct_rub(bigint,text,text,text,text,text,timestamptz,bigint,bigint) TO fx_proof_writer;
GRANT SELECT ON fx.fx_procurement_receipts TO fx_proof_reader;
