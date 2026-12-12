-- Одноразовая PG16. Не подключать к Migration Runner.
CREATE TABLE fx.fx_initial_preview (
    scope_id bigint PRIMARY KEY REFERENCES fx.fx_scopes(id),
    policy_id bigint NOT NULL,
    coverage_digest fx.digest NOT NULL,
    proof_digest fx.digest NOT NULL UNIQUE,
    control_digest fx.digest NOT NULL,
    expires_at timestamptz NOT NULL,
    generation bigint NOT NULL CHECK(generation=0),
    incident_epoch bigint NOT NULL CHECK(incident_epoch=0),
    FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_risk_policy_versions(id,scope_id)
);
CREATE TABLE fx.fx_initial_approval (
    scope_id bigint PRIMARY KEY REFERENCES fx.fx_initial_preview(scope_id),
    proof_digest fx.digest NOT NULL,
    actor name NOT NULL,
    approved_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE fx.fx_initial_audit (
    scope_id bigint PRIMARY KEY REFERENCES fx.fx_initial_approval(scope_id),
    event_type text NOT NULL DEFAULT 'INITIAL_ADMISSION' CHECK(event_type='INITIAL_ADMISSION'),
    admin_actor name NOT NULL,
    executor_actor name NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    proof_digest fx.digest NOT NULL
);
-- Отдельная аттестация охвата области; PRODUCT не может выступать источником
-- широкого допуска. Только специально допущенный синтетический fixture.
CREATE TABLE fx.fx_initial_coverage (
    scope_id bigint PRIMARY KEY REFERENCES fx.fx_scopes(id),
    scope_type text NOT NULL CHECK(scope_type IN ('GLOBAL','CURRENCY','SUPPLIER','SUPPLIER_CURRENCY','PRODUCT')),
    coverage_digest fx.digest NOT NULL,
    policy_id bigint NOT NULL,
    expires_at timestamptz NOT NULL CHECK(isfinite(expires_at)),
    FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_risk_policy_versions(id,scope_id)
);
CREATE TABLE fx.fx_independent_procurement (
    offer_id bigint PRIMARY KEY REFERENCES public.supplier_offers(id),
    receipt_id bigint UNIQUE REFERENCES fx.fx_procurement_receipts(id),
    source_digest fx.digest NOT NULL,
    procurement_group text NOT NULL,
    settlement_group text NOT NULL,
    pricing_group text NOT NULL,
    contract_group text NOT NULL CHECK(length(btrim(contract_group))>0),
    revision bigint NOT NULL DEFAULT 1 CHECK(revision>0),
    foreign_price_id bigint REFERENCES public.supplier_offer_prices(id),
    foreign_observed_at timestamptz,
    foreign_amount numeric,
    exposure_currency char(3) NOT NULL REFERENCES fx.currencies(code),
    expires_at timestamptz NOT NULL CHECK(isfinite(expires_at)),
    CHECK ((exposure_currency='RUB')=(receipt_id IS NOT NULL)),
    CHECK ((exposure_currency='RUB' AND num_nonnulls(foreign_price_id,foreign_observed_at,foreign_amount)=0)
        OR (exposure_currency<>'RUB' AND num_nonnulls(foreign_price_id,foreign_observed_at,foreign_amount)=3)),
    CHECK (length(btrim(procurement_group))>0 AND length(btrim(settlement_group))>0 AND length(btrim(pricing_group))>0)
);

CREATE FUNCTION fx.initial_control_digest(p_scope bigint) RETURNS text
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
  WITH target AS (SELECT * FROM fx.fx_scopes WHERE id=p_scope),
  parents AS (
    SELECT s.id FROM fx.fx_scopes s CROSS JOIN target t
    WHERE s.id=t.id OR s.scope_type='GLOBAL'
       OR s.scope_type='CURRENCY' AND s.currency=t.currency
       OR s.scope_type='SUPPLIER' AND s.supplier_id=t.supplier_id
  ),
  versions AS (
    SELECT 'risk' AS family,c.scope_id,c.policy_id,v.digest FROM fx.fx_risk_policy_current c
      JOIN fx.fx_risk_policy_versions v ON v.id=c.policy_id
    UNION ALL SELECT 'recalc',c.scope_id,c.policy_id,v.digest FROM fx.fx_recalculation_policy_current c
      JOIN fx.fx_recalculation_policy_versions v ON v.id=c.policy_id
    UNION ALL SELECT 'notification',c.scope_id,c.policy_id,v.digest FROM fx.fx_notification_policy_current c
      JOIN fx.fx_notification_policy_versions v ON v.id=c.policy_id
    UNION ALL SELECT 'poll.'||c.source_kind,c.scope_id,c.policy_id,v.digest FROM fx.fx_poll_policy_current c
      JOIN fx.fx_poll_policy_versions v ON v.id=c.policy_id
  )
  SELECT encode(sha256(convert_to(coalesce(jsonb_agg(to_jsonb(v) ORDER BY family,scope_id)::text,'[]'),'UTF8')),'hex')
    FROM versions v JOIN parents p ON p.id=v.scope_id;
$$;

CREATE FUNCTION fx.initial_eligible(p_scope bigint, p_policy bigint) RETURNS boolean
LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
 SELECT EXISTS (
   SELECT 1 FROM fx.fx_risk_states s JOIN fx.fx_risk_policy_current c ON c.scope_id=s.scope_id
   JOIN fx.fx_scopes scope ON scope.id=s.scope_id
   JOIN fx.fx_initial_coverage coverage ON coverage.scope_id=s.scope_id AND coverage.scope_type=scope.scope_type
   WHERE s.scope_id=p_scope AND c.policy_id=p_policy AND s.policy_id=p_policy AND coverage.policy_id=p_policy
   AND s.state='BLOCKED' AND s.reason_codes=ARRAY['UNINITIALIZED']::text[]
   AND s.generation=0 AND s.incident_epoch=0 AND coverage.expires_at>statement_timestamp()
   AND NOT EXISTS (SELECT 1 FROM fx.fx_initial_audit a WHERE a.scope_id=s.scope_id)
   AND NOT EXISTS (SELECT 1 FROM fx.fx_risk_events e WHERE e.scope_id=s.scope_id)
   AND NOT EXISTS (SELECT 1 FROM fx.fx_recovery_approvals r WHERE r.scope_id=s.scope_id)
   AND NOT EXISTS (SELECT 1 FROM fx.fx_confirmed_anchors a
     JOIN fx.fx_context_scope_versions v ON v.calculation_id=a.calculation_id WHERE v.scope_id=s.scope_id)
   AND NOT EXISTS (SELECT 1 FROM fx.fx_confirmed_anchors a
     JOIN fx.fx_calculation_contexts ctx ON ctx.calculation_id=a.calculation_id
     WHERE scope.scope_type='GLOBAL'
       OR scope.scope_type='PRODUCT' AND scope.master_product_id=ctx.master_product_id
       OR scope.scope_type='CURRENCY' AND scope.currency=ctx.sale_currency
       OR scope.scope_type='SUPPLIER' AND scope.supplier_id=ctx.supplier_id
       OR scope.scope_type='SUPPLIER_CURRENCY' AND scope.supplier_id=ctx.supplier_id
          AND scope.currency=ctx.sale_currency)
 );
$$;

CREATE FUNCTION fx.prepare_initial_admission(p_scope bigint,p_policy bigint,p_proof text,p_expiry timestamptz)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF session_user<>'fx_initial_service' THEN RAISE insufficient_privilege; END IF;
 IF NOT fx.initial_eligible(p_scope,p_policy) OR p_expiry<=statement_timestamp()
    OR p_expiry>statement_timestamp()+interval '10 minutes' THEN RETURN false; END IF;
 INSERT INTO fx.fx_initial_preview(scope_id,policy_id,coverage_digest,proof_digest,control_digest,expires_at,generation,incident_epoch)
 SELECT p_scope,p_policy,coverage_digest,p_proof,fx.initial_control_digest(p_scope),LEAST(expires_at,p_expiry),0,0
 FROM fx.fx_initial_coverage WHERE scope_id=p_scope ON CONFLICT DO NOTHING;
 RETURN FOUND;
END;
$$;

CREATE FUNCTION fx.approve_initial_admission(p_scope bigint,p_proof text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF session_user<>'fx_initial_admin' THEN RAISE insufficient_privilege; END IF;
 INSERT INTO fx.fx_initial_approval(scope_id,proof_digest,actor)
 SELECT scope_id,proof_digest,session_user FROM fx.fx_initial_preview p
 WHERE p.scope_id=p_scope AND p.proof_digest=p_proof AND p.expires_at>statement_timestamp()
 ON CONFLICT DO NOTHING;
 RETURN FOUND;
END;
$$;

CREATE FUNCTION fx.execute_initial_admission(p_scope bigint,p_live_proof text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
 preview fx.fx_initial_preview%ROWTYPE;
 approved fx.fx_initial_approval%ROWTYPE;
BEGIN
 IF session_user<>'fx_initial_service' THEN RAISE insufficient_privilege; END IF;
 PERFORM 1 FROM fx.fx_risk_states WHERE scope_id=p_scope FOR UPDATE;
 LOCK TABLE fx.fx_risk_policy_current,fx.fx_recalculation_policy_current,
    fx.fx_notification_policy_current,fx.fx_poll_policy_current,
    fx.fx_risk_events,fx.fx_recovery_approvals,fx.fx_confirmed_anchors IN SHARE MODE;
 PERFORM 1 FROM fx.fx_risk_policy_current WHERE scope_id=p_scope FOR SHARE;
 SELECT * INTO preview FROM fx.fx_initial_preview WHERE scope_id=p_scope;
 SELECT * INTO approved FROM fx.fx_initial_approval WHERE scope_id=p_scope;
 IF preview.proof_digest IS DISTINCT FROM p_live_proof OR approved.proof_digest IS DISTINCT FROM p_live_proof
    OR preview.control_digest IS DISTINCT FROM fx.initial_control_digest(p_scope)
    OR preview.expires_at<=clock_timestamp()
    OR NOT fx.initial_eligible(p_scope,preview.policy_id)
    OR NOT EXISTS (SELECT 1 FROM fx.fx_initial_coverage c
      WHERE c.scope_id=p_scope AND c.coverage_digest=preview.coverage_digest)
 THEN RETURN false; END IF;
 UPDATE fx.fx_risk_states SET state='NORMAL',generation=generation+1,reason_codes=ARRAY[]::text[],updated_at=clock_timestamp()
 WHERE scope_id=p_scope AND policy_id=preview.policy_id AND generation=preview.generation
   AND incident_epoch=preview.incident_epoch AND state='BLOCKED' AND reason_codes=ARRAY['UNINITIALIZED'];
 IF NOT FOUND THEN RETURN false; END IF;
 INSERT INTO fx.fx_initial_audit(scope_id,admin_actor,executor_actor,proof_digest)
 VALUES(p_scope,approved.actor,session_user,p_live_proof);
 RETURN true;
END;
$$;

CREATE TRIGGER fx_initial_preview_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON fx.fx_initial_preview
FOR EACH STATEMENT EXECUTE FUNCTION fx.reject_receipt_mutation();
CREATE TRIGGER fx_initial_approval_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON fx.fx_initial_approval
FOR EACH STATEMENT EXECUTE FUNCTION fx.reject_receipt_mutation();
CREATE TRIGGER fx_initial_audit_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON fx.fx_initial_audit
FOR EACH STATEMENT EXECUTE FUNCTION fx.reject_receipt_mutation();
REVOKE ALL ON fx.fx_initial_preview,fx.fx_initial_approval,fx.fx_initial_audit,fx.fx_initial_coverage,fx.fx_independent_procurement FROM PUBLIC;
REVOKE ALL ON FUNCTION fx.initial_control_digest(bigint),fx.initial_eligible(bigint,bigint),
  fx.prepare_initial_admission(bigint,bigint,text,timestamptz),
  fx.approve_initial_admission(bigint,text),fx.execute_initial_admission(bigint,text) FROM PUBLIC;
GRANT USAGE ON SCHEMA fx TO fx_initial_admin,fx_initial_service;
GRANT EXECUTE ON FUNCTION fx.approve_initial_admission(bigint,text) TO fx_initial_admin;
GRANT EXECUTE ON FUNCTION fx.prepare_initial_admission(bigint,bigint,text,timestamptz),
  fx.execute_initial_admission(bigint,text) TO fx_initial_service;

CREATE FUNCTION fx.lock_initial_inputs() RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF session_user<>'fx_initial_service' THEN RAISE insufficient_privilege; END IF;
 LOCK TABLE fx.fx_scopes,fx.fx_initial_coverage,fx.fx_risk_policy_current,fx.fx_recalculation_policy_current,
   fx.fx_notification_policy_current,fx.fx_poll_policy_current,fx.fx_offer_price_current,
   fx.supplier_fx_profile_current,fx.supplier_fx_profiles,fx.fx_batch_sources,
   public.pricing_rules,public.finance_tax_profiles,public.supplier_offers,
   public.supplier_offer_prices,public.supplier_offer_stocks,public.supplier_products,
   public.suppliers,public.pricing_calculations IN SHARE MODE;
END;
$$;
REVOKE ALL ON FUNCTION fx.lock_initial_inputs() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION fx.lock_initial_inputs() TO fx_initial_service;

CREATE FUNCTION fx.lock_publication_candidate(p_master bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF session_user<>'fx_initial_activator' THEN RAISE insufficient_privilege; END IF;
 LOCK TABLE fx.fx_publication_candidate,fx.fx_initial_coverage,fx.fx_independent_procurement,fx.fx_scopes,
   fx.fx_risk_states,fx.fx_risk_policy_current,fx.fx_recalculation_policy_current,
   fx.fx_notification_policy_current,fx.fx_poll_policy_current,fx.fx_risk_policy_versions,
   fx.fx_recalculation_policy_versions,fx.fx_notification_policy_versions,fx.fx_poll_policy_versions,
   fx.fx_offer_price_current,fx.supplier_fx_profile_current,fx.supplier_fx_profiles,
   fx.supplier_fx_profile_versions,fx.fx_batch_sources,fx.fx_batch_imports,fx.fx_calculation_contexts,
   public.pricing_rules,public.finance_tax_profiles,public.supplier_offers,
   public.supplier_offer_prices,public.supplier_offer_stocks,public.supplier_products,public.suppliers,
   public.pricing_calculations,public.master_categories,public.master_product_categories,
   public.supplier_category_mappings,public.product_match_decisions,public.publisher_settings IN SHARE MODE;
 PERFORM 1 FROM public.master_products WHERE id=p_master FOR UPDATE;
END;
$$;
REVOKE ALL ON FUNCTION fx.lock_publication_candidate(bigint) FROM PUBLIC;
