-- Надстройка над пустым кандидатом 06. Без конвертации исторических данных.
DROP FUNCTION fx.prepare_initial_admission(bigint,bigint,text,timestamptz),
 fx.execute_initial_admission(bigint,text),fx.approve_initial_admission(bigint,text);
REVOKE EXECUTE ON FUNCTION fx.lock_publication_candidate(bigint) FROM fx_initial_activator;
REVOKE EXECUTE ON FUNCTION fx.lock_initial_inputs() FROM fx_initial_service;

CREATE TABLE fx.tb_secret(actor name PRIMARY KEY, k bytea NOT NULL CHECK(length(k)=32));
CREATE TABLE fx.tb_attempt(
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 scope_id bigint NOT NULL REFERENCES fx.fx_scopes,
 actor name NOT NULL, evidence jsonb NOT NULL, expires_at timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(id,scope_id));
CREATE TABLE fx.tb_consent(
 attempt_id bigint PRIMARY KEY REFERENCES fx.tb_attempt, actor name NOT NULL,
 approved_at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE fx.tb_applied(
 scope_id bigint PRIMARY KEY, attempt_id bigint UNIQUE NOT NULL,
 FOREIGN KEY(attempt_id,scope_id) REFERENCES fx.tb_attempt(id,scope_id));
CREATE TABLE fx.tb_activation(
 calculation_id bigint PRIMARY KEY REFERENCES fx.fx_calculation_contexts(calculation_id),
 actor name NOT NULL, evidence jsonb NOT NULL, applied_at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE TABLE fx.tb_history(
 kind text NOT NULL, object_id bigint NOT NULL, revision bigint NOT NULL,
 body jsonb NOT NULL, digest text NOT NULL, issuer name NOT NULL,
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY(kind,object_id,revision));
-- После допуска повторное использование прежнего digest с более длинным сроком запрещено.
CREATE UNIQUE INDEX tb_unique_coverage ON fx.tb_history(object_id,(body->>'coverage_digest'))
 WHERE kind='fx_initial_coverage';
ALTER TABLE fx.fx_initial_coverage ADD COLUMN revision bigint NOT NULL DEFAULT 1,
 ADD COLUMN inventory text NOT NULL,
 ADD CONSTRAINT tb_inventory_binding CHECK(
   coverage_digest=encode(sha256(convert_to(inventory,'UTF8')),'hex')
   AND (inventory::jsonb->>'scope')::bigint IS NOT DISTINCT FROM scope_id
   AND (inventory::jsonb->>'type') IS NOT DISTINCT FROM scope_type
   AND coalesce(length(btrim(inventory::jsonb->>'inventory')),0)>0);
CREATE TRIGGER no_truncate_coverage BEFORE TRUNCATE ON fx.fx_initial_coverage
 FOR EACH STATEMENT EXECUTE FUNCTION fx.reject_receipt_mutation();
CREATE TRIGGER no_truncate_contract BEFORE TRUNCATE ON fx.fx_independent_procurement
 FOR EACH STATEMENT EXECUTE FUNCTION fx.reject_receipt_mutation();
CREATE FUNCTION fx.tb_version() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $$
DECLARE
 body jsonb := to_jsonb(NEW);
 key_id bigint := (body->>TG_ARGV[0])::bigint;
BEGIN
 IF TG_OP='DELETE' OR NEW.revision<>coalesce(OLD.revision,0)+1 OR
    (TG_OP='UPDATE' AND key_id IS DISTINCT FROM (to_jsonb(OLD)->>TG_ARGV[0])::bigint)
 THEN RAISE EXCEPTION 'invalid_revision'; END IF;
 INSERT INTO fx.tb_history(kind,object_id,revision,body,digest,issuer)
 VALUES(TG_TABLE_NAME,key_id,NEW.revision,body,encode(sha256(convert_to(body::text,'UTF8')),'hex'),session_user);
 RETURN NEW;
END $$;
CREATE TRIGGER version_coverage BEFORE INSERT OR UPDATE OR DELETE ON fx.fx_initial_coverage
 FOR EACH ROW EXECUTE FUNCTION fx.tb_version('scope_id');
CREATE TRIGGER version_contract BEFORE INSERT OR UPDATE OR DELETE ON fx.fx_independent_procurement
 FOR EACH ROW EXECUTE FUNCTION fx.tb_version('offer_id');
DO $$ DECLARE rel text;
BEGIN
 FOREACH rel IN ARRAY ARRAY['tb_attempt','tb_consent','tb_applied','tb_activation','tb_history'] LOOP
 EXECUTE format('CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON fx.%I
 FOR EACH STATEMENT EXECUTE FUNCTION fx.reject_receipt_mutation()',rel);
 END LOOP;
END $$;

-- Только фиксированный перечень блокировок. Следующее чтение в READ COMMITTED.
CREATE FUNCTION fx.tb_lock() RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF current_setting('transaction_isolation') <> 'read committed' THEN RAISE EXCEPTION 'isolation'; END IF;
 LOCK TABLE fx.tb_attempt,fx.tb_consent,fx.fx_risk_states IN SHARE ROW EXCLUSIVE MODE;
 LOCK TABLE fx.fx_initial_coverage,fx.fx_independent_procurement,fx.fx_scopes,
 fx.fx_risk_events,fx.fx_confirmed_anchors,fx.fx_recovery_approvals,
 fx.fx_risk_policy_current,fx.fx_recalculation_policy_current,fx.fx_notification_policy_current,
 fx.fx_poll_policy_current,fx.fx_risk_policy_versions,fx.fx_recalculation_policy_versions,
 fx.fx_notification_policy_versions,fx.fx_poll_policy_versions,fx.fx_offer_price_current,
 fx.supplier_fx_profile_current,fx.supplier_fx_profiles,fx.supplier_fx_profile_versions,
 fx.fx_batch_sources,fx.fx_batch_imports,fx.fx_procurement_receipts,fx.fx_calculation_contexts,
 public.pricing_rules,public.finance_tax_profiles,public.supplier_offers,
 public.supplier_offer_prices,public.supplier_offer_stocks,public.supplier_products,public.suppliers,
 public.pricing_calculations,public.master_categories,public.master_product_categories,public.master_products,
 public.supplier_categories,public.supplier_category_mappings,public.product_match_decisions,
 public.publisher_settings IN SHARE MODE;
END $$;

-- Подпись внешнего доверенного проверяющего. Ключ отсутствует у всех SQL-клиентов.
CREATE FUNCTION fx.tb_verify(body text, mac bytea) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE key_bytes bytea;
BEGIN
 SELECT k INTO STRICT key_bytes FROM fx.tb_secret WHERE actor=session_user;
 IF body IS NULL OR mac IS NULL OR mac IS DISTINCT FROM tb_crypto.hmac(
    convert_to(session_user::text||':'||pg_current_xact_id()::text||':'||body,'UTF8'),key_bytes,'sha256')
 THEN RAISE insufficient_privilege; END IF;
 RETURN body::jsonb;
END $$;

CREATE FUNCTION fx.tb_admit(body text, mac bytea) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
 p jsonb := fx.tb_verify(body,mac);
 e jsonb := p->'evidence';
 sid bigint := (e->>'scope_id')::bigint;
 pid bigint := (e->>'policy_id')::bigint;
 deadline timestamptz := (p->>'expires')::timestamptz;
 a fx.tb_attempt%ROWTYPE;
 consent name;
 proof text;
BEGIN
 IF NOT fx.initial_eligible(sid,pid) OR NOT EXISTS(
 SELECT FROM fx.fx_initial_coverage c JOIN fx.fx_scopes s ON c.scope_id=s.id
 WHERE s.id=sid AND c.expires_at>clock_timestamp() AND to_jsonb(c)=e->'coverage'
 AND (s.scope_type='PRODUCT')=(e ? 'calculation')
 AND e->>'control'=fx.initial_control_digest(sid)) THEN RETURN NULL; END IF;
 SELECT * INTO a FROM fx.tb_attempt WHERE scope_id=sid ORDER BY id DESC LIMIT 1;
 IF p->>'op'='prepare' AND session_user='fx_initial_service' THEN
   IF deadline IS NULL OR deadline<=clock_timestamp() OR deadline>clock_timestamp()+interval '10 minutes'
      OR (a.expires_at>clock_timestamp() AND a.evidence=e) THEN RETURN NULL; END IF;
   INSERT INTO fx.tb_attempt(scope_id,actor,evidence,expires_at)
     VALUES(sid,session_user,e,least(deadline,(e->'coverage'->>'expires_at')::timestamptz))
     RETURNING id INTO a.id;
   RETURN a.id;
 END IF;
 IF a.id IS DISTINCT FROM (p->>'attempt')::bigint OR a.evidence IS DISTINCT FROM e
    OR a.expires_at<=clock_timestamp() THEN RETURN NULL; END IF;
 IF p->>'op'='approve' AND session_user='fx_initial_admin' THEN
   INSERT INTO fx.tb_consent VALUES(a.id,session_user) ON CONFLICT DO NOTHING;
   IF FOUND THEN RETURN a.id; END IF;
   RETURN NULL;
 END IF;
 IF p->>'op'<>'execute' OR session_user<>'fx_initial_service' OR session_user<>a.actor THEN RETURN NULL; END IF;
 SELECT actor INTO consent FROM fx.tb_consent WHERE attempt_id=a.id;
 IF consent IS DISTINCT FROM 'fx_initial_admin' THEN RETURN NULL; END IF;
 proof := encode(sha256(convert_to(to_jsonb(a)::text,'UTF8')),'hex');
 UPDATE fx.fx_risk_states SET state='NORMAL',generation=generation+1,reason_codes=ARRAY[]::text[],updated_at=clock_timestamp()
 WHERE scope_id=sid AND policy_id=pid AND generation=0 AND incident_epoch=0
 AND state='BLOCKED' AND reason_codes=ARRAY['UNINITIALIZED'] AND clock_timestamp()<a.expires_at;
 IF NOT FOUND THEN RETURN NULL; END IF;
 INSERT INTO fx.tb_applied VALUES(sid,a.id);
 INSERT INTO fx.fx_initial_preview VALUES(sid,pid,e->'coverage'->>'coverage_digest',proof,e->>'control',a.expires_at,0,0);
 INSERT INTO fx.fx_initial_approval SELECT sid,proof,actor,approved_at FROM fx.tb_consent WHERE attempt_id=a.id;
 INSERT INTO fx.fx_initial_audit(scope_id,admin_actor,executor_actor,proof_digest) VALUES(sid,consent,session_user,proof);
 RETURN a.id;
END $$;
CREATE FUNCTION fx.tb_activate(body text,mac bytea) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
 p jsonb := fx.tb_verify(body,mac);
 m bigint := (p->>'master')::bigint;
 cid bigint := (p->>'calc')::bigint;
 c fx.fx_calculation_contexts%ROWTYPE;
BEGIN
 IF session_user<>'fx_initial_activator' OR p->>'op' IS DISTINCT FROM 'activate' THEN RAISE insufficient_privilege; END IF;
 SELECT * INTO STRICT c FROM fx.fx_calculation_contexts WHERE calculation_id=cid AND master_product_id=m
   AND sale_currency='RUB' AND retail_price=(p->>'price')::numeric AND offer_id=(p->>'offer')::bigint;
 IF (SELECT jsonb_agg(jsonb_build_array(s.id,r.generation,r.incident_epoch,r.policy_id) ORDER BY s.id)
    FROM fx.fx_scopes s JOIN fx.fx_risk_states r ON r.scope_id=s.id AND r.state='NORMAL'
    JOIN fx.fx_risk_policy_current v ON v.scope_id=s.id AND v.policy_id=r.policy_id
    JOIN fx.tb_applied a ON a.scope_id=s.id JOIN fx.tb_attempt t ON t.id=a.attempt_id
    JOIN fx.fx_initial_coverage cov ON cov.scope_id=s.id AND cov.expires_at>clock_timestamp()
      AND t.evidence->'coverage'=to_jsonb(cov)
    WHERE s.scope_type='GLOBAL' OR s.scope_type='CURRENCY' AND s.currency='RUB'
    OR s.scope_type='SUPPLIER' AND s.supplier_id=c.supplier_id
    OR s.scope_type='SUPPLIER_CURRENCY' AND s.supplier_id=c.supplier_id AND s.currency='RUB'
    OR s.scope_type='PRODUCT' AND s.master_product_id=m) IS DISTINCT FROM p->'versions'
    OR jsonb_array_length(p->'versions')<>5 THEN RETURN false; END IF;
 INSERT INTO fx.fx_calculation_states(master_product_id,sale_currency,state,target_vector_digest,active_calculation_id)
 VALUES(m,'RUB','CURRENT',p->>'digest',cid) ON CONFLICT(master_product_id,sale_currency) DO UPDATE
 SET state='CURRENT',target_vector_digest=excluded.target_vector_digest,active_calculation_id=cid,updated_at=now()
 WHERE fx_calculation_states.active_calculation_id IS NULL OR fx_calculation_states.active_calculation_id<cid;
 IF NOT FOUND THEN RETURN false; END IF;
 INSERT INTO fx.fx_context_scope_versions(calculation_id,scope_id,generation,incident_epoch,policy_id)
 SELECT cid,(x->>0)::bigint,(x->>1)::bigint,(x->>2)::bigint,(x->>3)::bigint FROM jsonb_array_elements(p->'versions') x;
 INSERT INTO public.master_product_prices(master_product_id,currency,retail_price,status,selected_offer_id,
 selected_supplier_id,calculation_id,calculated_at) VALUES(m,'RUB',c.retail_price,'active',c.offer_id,c.supplier_id,cid,clock_timestamp())
 ON CONFLICT(master_product_id,currency) DO UPDATE SET retail_price=excluded.retail_price,status='active',
 selected_offer_id=excluded.selected_offer_id,selected_supplier_id=excluded.selected_supplier_id,
 calculation_id=cid,calculated_at=excluded.calculated_at;
 INSERT INTO public.master_product_price_history(master_product_id,currency,retail_price,status,calculation_id)
 VALUES(m,'RUB',c.retail_price,'active',cid);
 INSERT INTO fx.tb_activation VALUES(cid,session_user,p);
 RETURN true;
END $$;

-- Только для закрытой транзакции Import Engine / Pricing. Нельзя перенести разрешение на другой xid.
CREATE FUNCTION fx.tb_write_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
 permit jsonb;
BEGIN
 IF session_user='itprovision_test_runner' THEN RETURN NULL; END IF;
 permit := fx.tb_verify(current_setting('itprovision.operation',true),
                        decode(current_setting('itprovision.signature',true),'hex'));
 IF session_user::text IS DISTINCT FROM 'fx_initial_'||TG_ARGV[0] OR
    permit->>'op' IS DISTINCT FROM TG_ARGV[0] THEN RAISE insufficient_privilege; END IF;
 RETURN NULL;
END $$;
CREATE TRIGGER guarded_price BEFORE INSERT ON public.pricing_calculations
 FOR EACH STATEMENT EXECUTE FUNCTION fx.tb_write_guard('pricing');
CREATE TRIGGER guarded_context BEFORE INSERT ON fx.fx_calculation_contexts
 FOR EACH STATEMENT EXECUTE FUNCTION fx.tb_write_guard('pricing');
REVOKE ALL ON FUNCTION fx.tb_admit(text,bytea),fx.tb_activate(text,bytea),fx.tb_verify(text,bytea),
 fx.tb_write_guard(),fx.tb_version(),fx.tb_lock() FROM PUBLIC;
