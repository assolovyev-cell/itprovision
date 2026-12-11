-- DRAFT ONLY; requires 011/012. No activation.
CREATE TABLE fx.fx_scopes(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, scope_type text NOT NULL CHECK(scope_type IN ('GLOBAL','CURRENCY','SUPPLIER','SUPPLIER_CURRENCY','PRODUCT')), currency char(3) REFERENCES fx.currencies(code), supplier_id bigint REFERENCES public.suppliers(id), master_product_id bigint REFERENCES public.master_products(id), UNIQUE NULLS NOT DISTINCT(scope_type,currency,supplier_id,master_product_id), CHECK((scope_type='GLOBAL' AND num_nonnulls(currency,supplier_id,master_product_id)=0) OR (scope_type='CURRENCY' AND currency IS NOT NULL AND num_nonnulls(currency,supplier_id,master_product_id)=1) OR (scope_type='SUPPLIER' AND supplier_id IS NOT NULL AND num_nonnulls(currency,supplier_id,master_product_id)=1) OR (scope_type='SUPPLIER_CURRENCY' AND supplier_id IS NOT NULL AND currency IS NOT NULL AND master_product_id IS NULL) OR (scope_type='PRODUCT' AND master_product_id IS NOT NULL AND num_nonnulls(currency,supplier_id,master_product_id)=1)));
CREATE TABLE fx.fx_risk_policy_versions(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), revision bigint NOT NULL CHECK(revision>0), rise_percent fx.positive, drop_pp fx.positive CHECK(drop_pp<=100), drop_relative fx.positive CHECK(drop_relative<=100), settlement_ttl_seconds integer CHECK(settlement_ttl_seconds BETWEEN 1 AND 259200), recovery_config jsonb NOT NULL DEFAULT '{}', digest fx.digest NOT NULL, created_by text NOT NULL, UNIQUE(scope_id,revision), UNIQUE(id,scope_id));
CREATE TABLE fx.fx_risk_policy_current(scope_id bigint PRIMARY KEY REFERENCES fx.fx_scopes(id), policy_id bigint NOT NULL, FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_risk_policy_versions(id,scope_id));
CREATE TABLE fx.fx_risk_states(scope_id bigint PRIMARY KEY REFERENCES fx.fx_scopes(id), policy_id bigint NOT NULL, generation bigint NOT NULL DEFAULT 0 CHECK(generation>=0), incident_epoch bigint NOT NULL DEFAULT 0 CHECK(incident_epoch>=0), state text NOT NULL DEFAULT 'BLOCKED' CHECK(state IN ('NORMAL','BLOCKED','RECOVERY')), reason_codes text[] NOT NULL DEFAULT ARRAY['UNINITIALIZED'], preview_digest fx.digest, updated_at timestamptz NOT NULL DEFAULT now(), FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_risk_policy_versions(id,scope_id));
CREATE INDEX fx_blocked_scopes ON fx.fx_risk_states(scope_id) WHERE state IN ('BLOCKED','RECOVERY');
CREATE TABLE fx.fx_context_scope_versions(calculation_id bigint REFERENCES fx.fx_calculation_contexts(calculation_id), scope_id bigint REFERENCES fx.fx_scopes(id), generation bigint NOT NULL CHECK(generation>=0), incident_epoch bigint NOT NULL CHECK(incident_epoch>=0), policy_id bigint NOT NULL, PRIMARY KEY(calculation_id,scope_id), FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_risk_policy_versions(id,scope_id));
CREATE TABLE fx.fx_risk_events(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), generation bigint NOT NULL CHECK(generation>=0), incident_epoch bigint NOT NULL CHECK(incident_epoch>=0), policy_id bigint NOT NULL, event_type text NOT NULL, reason_codes text[] NOT NULL, anchor_calculation_id bigint REFERENCES fx.fx_calculation_contexts(calculation_id), market_set_id bigint REFERENCES fx.fx_market_observation_sets(id), event_key fx.digest UNIQUE NOT NULL, actor text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_risk_policy_versions(id,scope_id));
CREATE INDEX fx_events_scope ON fx.fx_risk_events(scope_id,created_at DESC);
CREATE TABLE fx.fx_jobs(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), generation bigint NOT NULL CHECK(generation>=0), job_type text NOT NULL CHECK(job_type IN ('FX_RATE_REFRESH','FX_RECALCULATE')), status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','running','retry_wait','success','failed','cancelled')), priority integer NOT NULL DEFAULT 100, run_after timestamptz NOT NULL DEFAULT now(), lease_until timestamptz, lease_token uuid, heartbeat_at timestamptz, attempts integer NOT NULL DEFAULT 0 CHECK(attempts>=0), max_attempts integer NOT NULL DEFAULT 3 CHECK(max_attempts BETWEEN 1 AND 10), safe_error_code text, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(job_type,scope_id,generation), UNIQUE(id,scope_id,generation), CHECK(attempts<=max_attempts), CHECK(status<>'running' OR (lease_until IS NOT NULL AND lease_token IS NOT NULL AND heartbeat_at IS NOT NULL)));
CREATE INDEX fx_jobs_ready ON fx.fx_jobs(priority,run_after,id) WHERE status IN ('pending','retry_wait');
CREATE INDEX fx_jobs_lease ON fx.fx_jobs(lease_until) WHERE status='running';
CREATE TABLE fx.fx_recalc_intents(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), generation bigint NOT NULL CHECK(generation>=0), status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','dispatched','superseded')), job_id uuid, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(scope_id,generation), FOREIGN KEY(job_id,scope_id,generation) REFERENCES fx.fx_jobs(id,scope_id,generation), CHECK(status<>'dispatched' OR job_id IS NOT NULL));
CREATE INDEX fx_intents_pending ON fx.fx_recalc_intents(created_at) WHERE status='pending';
CREATE TABLE fx.fx_recalculation_runs(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), job_id uuid NOT NULL REFERENCES fx.fx_jobs(id), attempt integer NOT NULL CHECK(attempt>0), lease_token uuid NOT NULL, started_at timestamptz NOT NULL, ended_at timestamptz, status text NOT NULL CHECK(status IN ('running','success','failed','superseded')), result_digest fx.digest, UNIQUE(job_id,attempt), CHECK(ended_at IS NULL OR ended_at>=started_at));
CREATE TABLE fx.fx_recovery_approvals(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), generation bigint NOT NULL CHECK(generation>=0), incident_epoch bigint NOT NULL CHECK(incident_epoch>=0), policy_id bigint NOT NULL, preview_digest fx.digest NOT NULL, approved_by text NOT NULL, approved_at timestamptz NOT NULL DEFAULT now(), decision text NOT NULL CHECK(decision IN ('APPROVE','REJECT')), UNIQUE(scope_id,generation,incident_epoch,preview_digest), FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_risk_policy_versions(id,scope_id));
-- DRAFT: per-product/currency calculation progress, independent of scope risk.
-- Vector digest is canonical complete current scope/input vector, writer enforcement pending.
CREATE TABLE fx.fx_calculation_states(
 master_product_id bigint NOT NULL REFERENCES public.master_products(id),
 sale_currency char(3) NOT NULL REFERENCES fx.currencies(code),
 state text NOT NULL DEFAULT 'RECALC_REQUIRED' CHECK(state IN ('CURRENT','RECALC_REQUIRED','QUEUED','RUNNING','FAILED')),
 target_vector_digest fx.digest NOT NULL,
 active_calculation_id bigint,
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(master_product_id,sale_currency),
 FOREIGN KEY(master_product_id,sale_currency,active_calculation_id) REFERENCES fx.fx_calculation_contexts(master_product_id,sale_currency,calculation_id),
 CHECK(state <> 'CURRENT' OR active_calculation_id IS NOT NULL)
);
CREATE INDEX fx_calculation_pending ON fx.fx_calculation_states(state,updated_at) WHERE state <> 'CURRENT';
-- No persisted SAFE_PREVIOUS flag: read-time proof, CAS and transitions require service implementation.
-- 1.2: nullable overrides; GLOBAL completeness and scope admission require resolver/procedure.
CREATE TABLE fx.fx_recalculation_policy_versions(
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), revision bigint NOT NULL CHECK(revision>0),
 auto_enabled boolean, mode text CHECK(mode IN ('ANY_CHANGE','THRESHOLD','SCHEDULE','COMBINED','MANUAL')),
 rise_trigger_percent fx.positive, fall_trigger_percent fx.positive CHECK(fall_trigger_percent<=100),
 delay_seconds integer CHECK(delay_seconds>=0), interval_seconds integer CHECK(interval_seconds>0), batch_size integer CHECK(batch_size>0),
 max_attempts integer CHECK(max_attempts BETWEEN 1 AND 10), max_wait_seconds integer CHECK(max_wait_seconds>0),
 digest fx.digest NOT NULL, created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(scope_id,revision), UNIQUE(id,scope_id));
CREATE TABLE fx.fx_recalculation_policy_current(scope_id bigint PRIMARY KEY REFERENCES fx.fx_scopes(id), policy_id bigint NOT NULL, FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_recalculation_policy_versions(id,scope_id));
CREATE TABLE fx.fx_notification_policy_versions(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), revision bigint NOT NULL CHECK(revision>0), fall_notify_percent fx.positive CHECK(fall_notify_percent<=100), digest fx.digest NOT NULL, created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(scope_id,revision), UNIQUE(id,scope_id));
CREATE TABLE fx.fx_notification_policy_current(scope_id bigint PRIMARY KEY REFERENCES fx.fx_scopes(id), policy_id bigint NOT NULL, FOREIGN KEY(policy_id,scope_id) REFERENCES fx.fx_notification_policy_versions(id,scope_id));
CREATE TABLE fx.fx_poll_policy_versions(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), source_kind text NOT NULL CHECK(source_kind IN ('CBR','SUPPLIER','MARKET')), revision bigint NOT NULL CHECK(revision>0), poll_seconds integer CHECK(poll_seconds>0), digest fx.digest NOT NULL, created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(scope_id,source_kind,revision), UNIQUE(id,scope_id,source_kind));
CREATE TABLE fx.fx_poll_policy_current(scope_id bigint REFERENCES fx.fx_scopes(id), source_kind text, policy_id bigint NOT NULL, PRIMARY KEY(scope_id,source_kind), FOREIGN KEY(policy_id,scope_id,source_kind) REFERENCES fx.fx_poll_policy_versions(id,scope_id,source_kind));
-- Generic audit reference: family-specific FK/old-new scope checks require procedure (not enforced by this draft).
CREATE TABLE fx.fx_policy_activation_events(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, scope_id bigint NOT NULL REFERENCES fx.fx_scopes(id), family text NOT NULL CHECK(family IN ('RISK','RECALCULATION','NOTIFICATION','POLL')), source_kind text CHECK(source_kind IN ('CBR','SUPPLIER','MARKET')), old_version_id bigint, new_version_id bigint NOT NULL, actor text NOT NULL CHECK(length(btrim(actor))>0), reason text NOT NULL CHECK(length(btrim(reason))>0), created_at timestamptz NOT NULL DEFAULT now(), CHECK((family='POLL')=(source_kind IS NOT NULL)));
ALTER TABLE fx.fx_risk_policy_versions ADD COLUMN created_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE fx.fx_calculation_states ADD COLUMN pending_since timestamptz;
ALTER TABLE fx.fx_jobs ADD COLUMN resolved_policy_digest fx.digest;
-- No defaults seeded; POLICY_DEFAULTS.json is a design input for future activation procedure.
-- Current risk state policy_id is same-scope legacy draft FK; resolved multi-scope vector representation must be refined before execution.

-- Diagnostic snapshots; no activation or application writer privilege.
CREATE TABLE fx.fx_resolved_vector_candidates (
    digest fx.digest PRIMARY KEY,
    supplier_id bigint NOT NULL REFERENCES public.suppliers(id),
    currency char(3) NOT NULL REFERENCES fx.currencies(code),
    members jsonb NOT NULL CHECK (jsonb_typeof(members)='array' AND jsonb_array_length(members)=24),
    resolved_values jsonb NOT NULL,
    origins jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON SCHEMA fx FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA fx FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA fx FROM PUBLIC;
