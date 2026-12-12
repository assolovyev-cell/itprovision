-- ITProvision G1-F51-01 / STORAGE CANDIDATE 1.0
-- DRAFT ONLY. NOT RUN. НЕ МИГРАЦИЯ. НЕ ВКЛЮЧАТЬ В MIGRATION RUNNER.
-- Основание: Storage Design 1.0, commit 28bcf1ce22b9c46e6f44691ea1440eec8e8a5e42.
-- Не выполнять без отдельного разрешения владельца на точный SHA-256,
-- идентичность disposable PostgreSQL 16 и утверждённую программу.
-- Внешний Migration Gate / PRE fingerprint обязательны.
-- Данный текст не проверяет идентичность кластера и не заменяет Gate.
-- Один install transaction; при любом отказе исполнитель обязан остановиться
-- и выполнить rollback. Повторное применение не предусмотрено.
BEGIN;

CREATE TABLE public.master_product_quote_mode_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    master_product_id bigint NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    old_mode text NOT NULL CHECK (old_mode IN ('AUTO', 'REQUEST')),
    new_mode text NOT NULL CHECK (new_mode IN ('AUTO', 'REQUEST')),
    actor text NOT NULL CHECK (length(btrim(actor)) > 0),
    reason text NOT NULL CHECK (length(btrim(reason)) > 0),
    created_at timestamptz NOT NULL,
    operation_id uuid NOT NULL,
    CONSTRAINT mpqm_events_master_fk FOREIGN KEY (master_product_id)
        REFERENCES public.master_products(id) ON DELETE RESTRICT,
    CONSTRAINT mpqm_events_revision_uq UNIQUE (master_product_id, revision),
    CONSTRAINT mpqm_events_current_uq UNIQUE (master_product_id, revision, new_mode),
    CONSTRAINT mpqm_events_operation_uq UNIQUE (operation_id),
    CONSTRAINT mpqm_events_changed_ck CHECK (old_mode <> new_mode)
);

CREATE TABLE public.master_product_quote_modes (
    master_product_id bigint PRIMARY KEY,
    mode text NOT NULL CHECK (mode IN ('AUTO', 'REQUEST')),
    revision bigint NOT NULL CHECK (revision > 0),
    updated_at timestamptz NOT NULL,
    updated_by text NOT NULL CHECK (length(btrim(updated_by)) > 0),
    CONSTRAINT mpqm_master_fk FOREIGN KEY (master_product_id)
        REFERENCES public.master_products(id) ON DELETE RESTRICT,
    CONSTRAINT mpqm_current_event_fk FOREIGN KEY (master_product_id, revision, mode)
        REFERENCES public.master_product_quote_mode_events(master_product_id, revision, new_mode)
        ON DELETE RESTRICT
);

-- Защита append-only истории от обычного UPDATE/DELETE/TRUNCATE.
-- Не доказывает неизменяемость против владельца объекта или суперпользователя.
CREATE FUNCTION public.mpqm_reject_event_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $body$
BEGIN
    RAISE EXCEPTION 'quote_mode_event_immutable' USING ERRCODE = '55000';
END;
$body$;

CREATE TRIGGER mpqm_events_immutable_row
    BEFORE UPDATE OR DELETE ON public.master_product_quote_mode_events
    FOR EACH ROW EXECUTE FUNCTION public.mpqm_reject_event_mutation();

CREATE TRIGGER mpqm_events_immutable_truncate
    BEFORE TRUNCATE ON public.master_product_quote_mode_events
    FOR EACH STATEMENT EXECUTE FUNCTION public.mpqm_reject_event_mutation();

-- Только новые объекты; никаких изменений существующих ролей и grants.
-- REVOKE PUBLIC не устраняет grants из default privileges и membership.
-- До install требуется inventory и подтверждение фактического owner/grants.
REVOKE ALL ON TABLE public.master_product_quote_modes,
                    public.master_product_quote_mode_events FROM PUBLIC;
REVOKE ALL ON SEQUENCE public.master_product_quote_mode_events_id_seq FROM PUBLIC;
REVOKE ALL ON FUNCTION public.mpqm_reject_event_mutation() FROM PUBLIC;

-- Намеренно отсутствуют:
-- seed/backfill, DML, runtime grants, writer procedure, автоматический replay,
-- изменение master_product_prices, FX, Publisher и исторических миграций.
-- SQL-структура сама не устанавливает актуальность eligibility, actor identity,
-- последовательность ревизий, согласованность actor/time или CAS.
-- До отдельного защищённого write path эксплуатация запрещена.
COMMIT;
