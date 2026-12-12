-- Candidate only. Install after the pinned writer fixture, outside startup.
-- Кандидат 03 допускал запись только одной строки на запуск.
ALTER TABLE fx.fx_procurement_receipts DROP CONSTRAINT fx_procurement_receipts_sync_run_id_key;
CREATE INDEX fx_procurement_receipts_run ON fx.fx_procurement_receipts(sync_run_id);
CREATE TABLE fx.fx_batch_sources (
    digest fx.digest PRIMARY KEY,
    supplier_id bigint NOT NULL REFERENCES public.suppliers(id),
    city text NOT NULL,
    observed_at timestamptz NOT NULL,
    document text NOT NULL,
    accepted boolean NOT NULL DEFAULT false,
    CHECK (digest=encode(sha256(convert_to(document,'UTF8')),'hex'))
);
CREATE UNIQUE INDEX fx_batch_source_identity ON fx.fx_batch_sources
    (supplier_id, city, ((document::jsonb->>'snapshot_id')));
CREATE TABLE fx.fx_batch_imports (
    digest fx.digest PRIMARY KEY REFERENCES fx.fx_batch_sources(digest),
    run_id bigint NOT NULL UNIQUE REFERENCES public.supplier_sync_runs(id)
);

CREATE TABLE fx.fx_batch_run_origins (
    run_id bigint PRIMARY KEY REFERENCES public.supplier_sync_runs(id),
    digest fx.digest NOT NULL REFERENCES fx.fx_batch_sources(digest),
    origin_xact xid8 NOT NULL
);
CREATE FUNCTION fx.capture_batch_run_origin() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    source_digest text := nullif(current_setting('itprovision.batch_digest',true),'');
BEGIN
    IF source_digest IS NOT NULL AND NEW.status='running' AND session_user='itprovision_test_runner' THEN
        INSERT INTO fx.fx_batch_run_origins
        SELECT NEW.id,s.digest,pg_current_xact_id() FROM fx.fx_batch_sources s
        WHERE s.digest=source_digest AND s.accepted AND s.supplier_id=NEW.supplier_id;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER fx_capture_batch_run_origin AFTER INSERT ON public.supplier_sync_runs
FOR EACH ROW EXECUTE FUNCTION fx.capture_batch_run_origin();
REVOKE ALL ON fx.fx_batch_run_origins FROM PUBLIC;
REVOKE ALL ON FUNCTION fx.capture_batch_run_origin() FROM PUBLIC;

CREATE FUNCTION fx.record_price_batch(p_digest text, p_run bigint, p_rows jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    source fx.fx_batch_sources%ROWTYPE;
    entry jsonb;
    submitted_raw text;
    item record;
    history record;
    version_id bigint;
    generation_now bigint;
    proof_id bigint;
    raw numeric;
    cents numeric;
    raw_text text;
    source_row jsonb;
    expected_count integer;
    row_key text;
    snapshot_key text;
    xid_now xid := pg_current_xact_id()::xid;
BEGIN
    SELECT * INTO STRICT source FROM fx.fx_batch_sources
     WHERE digest=p_digest AND accepted FOR SHARE;
    IF jsonb_typeof(p_rows) IS DISTINCT FROM 'array' OR jsonb_array_length(p_rows)=0 THEN
        RAISE EXCEPTION 'empty provenance batch';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM fx.fx_batch_run_origins
         WHERE run_id=p_run AND digest=p_digest AND origin_xact=pg_current_xact_id()) THEN
        RAISE EXCEPTION 'run must originate in current transaction from admitted snapshot';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.supplier_sync_runs
        WHERE id=p_run AND supplier_id=source.supplier_id AND xmin=xid_now AND status='success' AND is_complete
          AND offers_count=jsonb_array_length(source.document::jsonb->'rows')) THEN
        RAISE EXCEPTION 'run must be complete and owned by current transaction';
    END IF;
    IF (SELECT count(*) FROM public.supplier_sync_runs WHERE supplier_id=source.supplier_id
          AND xmin=xid_now AND status='success' AND is_complete) <> 1 THEN
        RAISE EXCEPTION 'ambiguous current transaction run';
    END IF;
    IF (source.document::jsonb->>'complete') IS DISTINCT FROM 'true'
       OR (source.document::jsonb->>'city') IS DISTINCT FROM source.city
       OR (source.document::jsonb->>'observed_at')::timestamptz IS DISTINCT FROM source.observed_at THEN
        RAISE EXCEPTION 'admitted source metadata mismatch';
    END IF;
    snapshot_key := source.document::jsonb->>'snapshot_id';
    IF snapshot_key IS NULL OR snapshot_key !~ '^[A-Za-z0-9._:-]{1,160}$' THEN
        RAISE EXCEPTION 'invalid snapshot identity';
    END IF;
    SELECT count(*) INTO expected_count
      FROM jsonb_array_elements(source.document::jsonb->'rows') batch_row
      CROSS JOIN (VALUES ('order'),('priceList')) kinds(api_name)
     WHERE batch_row->'price'->api_name->>'value' IS NOT NULL;
    IF expected_count<>jsonb_array_length(p_rows) THEN
        RAISE EXCEPTION 'incomplete provenance batch';
    END IF;
    INSERT INTO fx.fx_batch_imports VALUES (p_digest,p_run);
    FOR entry IN SELECT value FROM jsonb_array_elements(p_rows) LOOP
        SELECT h.id,h.offer_id,h.price_type,h.amount,p.external_id
          INTO STRICT history
          FROM public.supplier_price_history h
          JOIN public.supplier_offers o ON o.id=h.offer_id AND o.shipment_city=source.city
          JOIN public.supplier_products p ON p.id=o.supplier_product_id AND p.supplier_id=source.supplier_id
         WHERE h.id=(entry->>'history_id')::bigint AND h.xmin=xid_now AND h.currency='RUB'
           AND h.price_type IN ('order','price_list');
        SELECT value INTO STRICT source_row
          FROM jsonb_array_elements(source.document::jsonb->'rows')
         WHERE value->'product'->>'itemId'=history.external_id;
        submitted_raw := entry->>'raw';
        entry := source_row->'price'->(CASE history.price_type WHEN 'order' THEN 'order' ELSE 'priceList' END);
        raw_text := entry->>'value';
        IF entry->>'currency' IS DISTINCT FROM 'RUB' OR raw_text IS NULL
           OR raw_text !~ '^[0-9]{1,14}([.][0-9]{1,60})?$'
           OR raw_text::numeric<=0 OR round(raw_text::numeric,6) IS DISTINCT FROM history.amount THEN
            RAISE EXCEPTION 'source price does not match history';
        END IF;
        raw := raw_text::numeric;
        IF submitted_raw IS NULL OR submitted_raw::numeric IS DISTINCT FROM raw THEN
            RAISE EXCEPTION 'adapter raw amount differs from admitted source';
        END IF;
        SELECT f.id INTO STRICT version_id FROM fx.supplier_fx_profiles p
          JOIN fx.supplier_fx_profile_current c ON c.profile_id=p.id
          JOIN fx.supplier_fx_profile_versions f ON f.id=c.version_id
         WHERE p.supplier_id=source.supplier_id AND p.enabled AND p.currency='RUB'
           AND f.formula_type='IDENTITY' AND f.exposure_kind='PURE_RUB'
           AND f.effective_from<=source.observed_at
           AND source.observed_at>statement_timestamp()-make_interval(secs=>f.ttl_seconds)
           AND source.observed_at<=statement_timestamp()
         FOR SHARE OF p,c,f;
        SELECT id,observed_at,amount,currency INTO STRICT item FROM public.supplier_offer_prices
         WHERE offer_id=history.offer_id AND price_type=history.price_type AND xmin=xid_now;
        IF item.observed_at IS DISTINCT FROM source.observed_at OR item.amount IS DISTINCT FROM history.amount
           OR item.currency IS DISTINCT FROM 'RUB' THEN
            RAISE EXCEPTION 'current row mismatch';
        END IF;
        row_key := encode(sha256(convert_to(jsonb_build_array(history.external_id,history.price_type)::text,'UTF8')),'hex');
        SELECT generation INTO generation_now FROM fx.fx_offer_price_current
         WHERE offer_id=history.offer_id AND price_type=history.price_type FOR UPDATE;
        IF coalesce(generation_now,0)>0 AND EXISTS (
            SELECT 1 FROM fx.fx_procurement_receipts r WHERE r.offer_id=history.offer_id
             AND r.price_type=history.price_type AND r.observed_at>=source.observed_at) THEN
            RAISE EXCEPTION 'source observation did not advance';
        END IF;
        generation_now := coalesce(generation_now,0)+1;
        cents := trunc(raw*100);
        IF raw*100-cents>0.5 OR (raw*100-cents=0.5 AND mod(cents,2)=1) THEN cents := cents+1; END IF;
        INSERT INTO fx.fx_procurement_snapshots(offer_id,supplier_id,price_type,original_currency,normalized_rub,
             proof_status,exposure_kind,sync_run_id,history_id,observed_at,source_digest,evidence_digest)
        VALUES(history.offer_id,source.supplier_id,history.price_type,'RUB',cents/100,'UNKNOWN','PURE_RUB',p_run,
             history.id,source.observed_at,p_digest,row_key) RETURNING id INTO proof_id;
        INSERT INTO fx.fx_procurement_receipts(offer_id,supplier_id,price_type,source_code,snapshot_key,row_key,
             raw_amount,observed_at,payload_digest,profile_version_id,sync_run_id,history_id,procurement_snapshot_id,generation)
        VALUES(history.offer_id,source.supplier_id,history.price_type,'batch-api',snapshot_key,row_key,raw,
             source.observed_at,p_digest,version_id,p_run,history.id,proof_id,generation_now);
        INSERT INTO fx.fx_offer_price_current(offer_id,price_type,legacy_price_id,procurement_snapshot_id,generation,state)
        VALUES(history.offer_id,history.price_type,item.id,proof_id,generation_now,'UNKNOWN')
        ON CONFLICT(offer_id,price_type) DO UPDATE SET legacy_price_id=excluded.legacy_price_id,
            procurement_snapshot_id=excluded.procurement_snapshot_id,generation=excluded.generation,state='UNKNOWN';
    END LOOP;
END;
$$;

REVOKE ALL ON fx.fx_batch_sources,fx.fx_batch_imports FROM PUBLIC;
REVOKE ALL ON FUNCTION fx.record_price_batch(text,bigint,jsonb) FROM PUBLIC;
