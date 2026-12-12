"""Живое доказательство областей и атомарная активация в одноразовой PG16."""
from datetime import datetime, timezone
from decimal import Decimal
import json

from db import connect, require_test_target
from fx_batch_pricing import batch_dependency_digest, load_batch_decision
from fx_controls import FAMILIES, PolicyVersion, resolve_vector
from fx_writer_context_candidate import _digest
from pricing import financial_snapshot


def scope_snapshot(conn, master_id, supplier_id, now, *, lock=False):
    """PRODUCT участвует только как независимое состояние, не как override."""
    # Один порядок блокировок и защита от фантомного добавления политик в тестовой активации.
    if lock:
        conn.execute("""LOCK TABLE fx.fx_scopes,fx.fx_risk_states,fx.fx_risk_policy_current,
                      fx.fx_recalculation_policy_current,fx.fx_notification_policy_current,
                      fx.fx_poll_policy_current IN SHARE MODE""")
    rows = conn.execute("""
        SELECT s.id,s.scope_type,s.supplier_id,s.currency,st.state,st.generation,st.incident_epoch,
               st.policy_id,cur.policy_id AS current_policy_id
          FROM fx.fx_scopes s LEFT JOIN fx.fx_risk_states st ON st.scope_id=s.id
          LEFT JOIN fx.fx_risk_policy_current cur ON cur.scope_id=s.id
         WHERE s.scope_type='GLOBAL'
            OR (s.scope_type='CURRENCY' AND s.currency='RUB')
            OR (s.scope_type='SUPPLIER' AND s.supplier_id=%s)
            OR (s.scope_type='SUPPLIER_CURRENCY' AND s.supplier_id=%s AND s.currency='RUB')
            OR (s.scope_type='PRODUCT' AND s.master_product_id=%s)
         ORDER BY s.id
    """, (supplier_id,supplier_id,master_id)).fetchall()
    # Консервативный барьер кандидата: отсутствие состояния нельзя считать NORMAL.
    expected = {"GLOBAL","CURRENCY","SUPPLIER","SUPPLIER_CURRENCY","PRODUCT"}
    if {r["scope_type"] for r in rows} != expected or any(
        r["state"] != "NORMAL" or r["policy_id"] is None or r["policy_id"] != r["current_policy_id"] for r in rows
    ):
        return None
    for row in rows:
        audited = conn.execute("""SELECT 1 FROM fx.fx_initial_audit audit
          JOIN fx.fx_initial_preview preview USING(scope_id)
          JOIN fx.fx_initial_coverage c USING(scope_id)
          WHERE audit.scope_id=%s AND c.expires_at>%s AND c.coverage_digest=preview.coverage_digest
            AND preview.control_digest=fx.initial_control_digest(audit.scope_id)""",
          (row["id"],now)).fetchone()
        if audited is None:
            return None
    policy = policy_vector(conn, supplier_id, rows, lock=lock)
    if policy is None:
        return None
    vector, members = policy
    scopes = [(r["id"],r["generation"],r["incident_epoch"],r["policy_id"]) for r in rows]
    return scopes, _digest({"resolved":vector.diagnostic_digest,"versions":members,"states":scopes})


def policy_vector(conn, supplier_id, rows, *, lock=False):
    """Фиксирует живые версии настроек, включая отсутствующие overrides."""
    ids = {r["id"]:r for r in rows if r["scope_type"] != "PRODUCT"}
    versions = []
    members = []
    # Имена таблиц заданы закрытым перечнем, никогда не поступают от вызывающего кода.
    for family, table in (("risk","risk"),("recalculation","recalculation"),
                          ("notification","notification"),("poll","poll")):
        source = " AND v.source_kind=c.source_kind" if family == "poll" else ""
        records = conn.execute(f"""
            SELECT c.scope_id,v.id,v.revision,to_jsonb(v)::text AS payload
              FROM fx.fx_{table}_policy_current c
              JOIN fx.fx_{table}_policy_versions v ON v.id=c.policy_id AND v.scope_id=c.scope_id{source}
             WHERE c.scope_id=ANY(%s) ORDER BY c.scope_id,v.id
        """ + (" FOR SHARE OF v" if lock else ""), (list(ids),)).fetchall()
        for rec in records:
            scope = ids[rec["scope_id"]]
            data = json.loads(rec["payload"],parse_float=Decimal)
            actual_family = "poll."+data["source_kind"] if family == "poll" else family
            values = {k:v for k,v in data.items() if k in FAMILIES[actual_family]}
            if family == "poll":
                values["interval_seconds"] = data["poll_seconds"]
            versions.append(PolicyVersion(scope["supplier_id"], scope["currency"], actual_family,rec["revision"],values))
            members.append((actual_family,rec["scope_id"],rec["id"],rec["revision"],data["digest"]))
    try:
        vector = resolve_vector(supplier_id,"RUB",versions)
    except ValueError:
        return None
    return vector, members


def live_financial_proof(conn, master_id, calculation_id, now, *, lock=False):
    decision, _, receipts = load_batch_decision(conn,master_id,now,lock=lock)
    if decision is None:
        return None
    chosen = decision["candidate"]
    receipt = receipts[decision["row"]["price_id"]]
    record = conn.execute("""
        SELECT ctx.input_digest,ctx.dependency_digest,ctx.rule_digest,ctx.tax_basis_digest,
               ctx.procurement_snapshot_id,ctx.retail_price,pc.explanation,pc.retail_price AS calculated_price
          FROM fx.fx_calculation_contexts ctx
          JOIN public.pricing_calculations pc ON pc.id=ctx.calculation_id
         WHERE ctx.calculation_id=%s AND ctx.master_product_id=%s AND ctx.sale_currency='RUB'
           AND ctx.offer_id=%s AND ctx.supplier_id=%s AND pc.master_product_id=ctx.master_product_id
           AND pc.selected_offer_id=ctx.offer_id AND pc.selected_supplier_id=ctx.supplier_id
           AND pc.currency='RUB' AND pc.status='calculated'
    """ + (" FOR SHARE OF ctx,pc" if lock else ""), (calculation_id,master_id,chosen.offer_id,chosen.supplier_id)).fetchone()
    snapshot = financial_snapshot(decision)
    if (record is None or record["procurement_snapshot_id"] != receipt["procurement_snapshot_id"]
        or record["input_digest"] != _digest(snapshot) or record["rule_digest"] != _digest(snapshot["commercial"]["rule"])
        or record["tax_basis_digest"] != _digest(decision["financial_report"]["tax_profiles"])
        or record["dependency_digest"] != batch_dependency_digest(receipt,decision["row"])
        or record["calculated_price"] != record["retail_price"] or record["retail_price"] != decision["retail"]
        or record["explanation"].get("financial_snapshot_v2") != snapshot):
        return None
    return chosen, decision["retail"], _digest({"input":record["input_digest"],
                                                "procurement":record["dependency_digest"]}), receipt


def _live_proof(conn, master_id, calculation_id, now, *, lock=False):
    base = live_financial_proof(conn, master_id, calculation_id, now, lock=lock)
    if base is None:
        return None
    chosen, price, financial_digest, receipt = base
    scope = scope_snapshot(conn,master_id,chosen.supplier_id,now,lock=lock)
    if scope is None:
        return None
    versions, policy_digest = scope
    return chosen, price, versions, _digest({"policy":policy_digest,"financial":financial_digest}), receipt


def activation_evidence(conn, master_id, calculation_id, now, *, lock=False):
    from creatium_connector import _eligible_offers, product_eligibility
    proof = _live_proof(conn,master_id,calculation_id,now,lock=lock)
    if proof is None:
        return None
    chosen, price, versions, digest, receipt = proof
    # Проверки доступа товара применяются независимо от денежного доказательства.
    eligibility_rows = _eligible_offers(conn,master_id,now)
    allowed = {r["offer_id"] for r in eligibility_rows}
    independence = _independence_digest(conn,chosen,eligibility_rows,now,receipt["id"],receipt["batch_digest"])
    if independence is None:
        return None
    digest = _digest({"scope_financial":digest,"independence":independence})
    if chosen.offer_id not in allowed:
        return None
    checks = product_eligibility(conn,master_id)
    settings = conn.execute("SELECT currency FROM public.publisher_settings WHERE id=1").fetchone()
    if not checks["eligible"] or settings is None or settings["currency"].strip().upper() != "RUB":
        return None
    return chosen, price, versions, digest


def activate_calculation(master_id, calculation_id, *, principal_connection=None):
    """Транзакционный кандидат. Никаких переходов risk_state или выдачи разрешения."""
    require_test_target()
    if principal_connection is not None:
        from psycopg import IsolationLevel

        # В READ COMMITTED следующий запрос после definer lock получает
        # снимок после любого блокирующего commit, а не до ожидания.
        principal_connection.isolation_level = IsolationLevel.READ_COMMITTED
    with (connect(purpose="integration",repeatable_read=True) if principal_connection is None
          else principal_connection) as conn:
        # Берём до первого чтения также блокировку финансовых входов от
        # конкурентного изменения. Консервативно для одноразового кандидата.
        from psycopg.errors import UndefinedTable

        if principal_connection is not None:
            # Эта ветвь только для изолированного авторизованного principal.
            conn.execute("SELECT fx.lock_publication_candidate(%s)",(master_id,))
        else:
            try:
                with conn.transaction():
                    conn.execute("""LOCK TABLE fx.fx_publication_candidate,fx.fx_initial_coverage,fx.fx_independent_procurement,fx.fx_scopes,fx.fx_risk_states,fx.fx_risk_policy_current,
                                 fx.fx_recalculation_policy_current,fx.fx_notification_policy_current,fx.fx_poll_policy_current,
                                 public.pricing_rules,public.finance_tax_profiles,public.supplier_offer_stocks,
                                 public.suppliers,public.master_categories,public.master_product_categories,
                                 public.supplier_category_mappings,public.product_match_decisions,public.publisher_settings IN SHARE MODE""")
            except UndefinedTable:
                return False
            conn.execute("SELECT id FROM public.master_products WHERE id=%s FOR UPDATE", (master_id,)).fetchone()
        now = datetime.now(timezone.utc)
        evidence = activation_evidence(conn,master_id,calculation_id,now,lock=principal_connection is None)
        if evidence is None:
            return False
        chosen, price, versions, digest = evidence
        inserted = conn.execute("""INSERT INTO fx.fx_calculation_states
          (master_product_id,sale_currency,state,target_vector_digest,active_calculation_id)
          VALUES (%s,'RUB','CURRENT',%s,%s) ON CONFLICT(master_product_id,sale_currency) DO UPDATE
          SET state='CURRENT',target_vector_digest=excluded.target_vector_digest,
              active_calculation_id=excluded.active_calculation_id,updated_at=now()
          WHERE fx_calculation_states.active_calculation_id IS NULL
          OR fx_calculation_states.active_calculation_id<excluded.active_calculation_id""",
          (master_id,digest,calculation_id)).rowcount
        if not inserted:
            return False
        for scope_id,generation,epoch,policy_id in versions:
            conn.execute("""INSERT INTO fx.fx_context_scope_versions(calculation_id,scope_id,generation,incident_epoch,policy_id)
              VALUES (%s,%s,%s,%s,%s)""", (calculation_id,scope_id,generation,epoch,policy_id))
        conn.execute("""INSERT INTO public.master_product_prices(master_product_id,currency,retail_price,status,
          selected_offer_id,selected_supplier_id,calculation_id,calculated_at)
          VALUES (%s,'RUB',%s,'active',%s,%s,%s,now()) ON CONFLICT(master_product_id,currency) DO UPDATE SET
          retail_price=excluded.retail_price,status='active',selected_offer_id=excluded.selected_offer_id,
          selected_supplier_id=excluded.selected_supplier_id,calculation_id=excluded.calculation_id,calculated_at=now()""",
          (master_id,price,chosen.offer_id,chosen.supplier_id,calculation_id))
        conn.execute("""INSERT INTO public.master_product_price_history(master_product_id,currency,retail_price,status,calculation_id)
          VALUES (%s,'RUB',%s,'active',%s)""", (master_id,price,calculation_id))
        return True


def _independence_digest(conn, chosen, offers, now, receipt_id, source_digest):
    ids = [row["offer_id"] for row in offers]
    foreign = conn.execute("""
        SELECT DISTINCT p.offer_id,p.currency,sp.supplier_id,p.id AS price_id,p.observed_at,p.amount
          FROM public.supplier_offer_prices p JOIN public.supplier_offers o ON o.id=p.offer_id
          JOIN public.supplier_products sp ON sp.id=o.supplier_product_id
         WHERE p.offer_id=ANY(%s) AND p.price_type IN ('order','price_list')
           AND p.currency IS NOT NULL AND p.currency<>'RUB' AND p.amount>0
    """, (ids,)).fetchall()
    if not foreign:
        return _digest({"mixed":[]})
    declarations = conn.execute("""SELECT * FROM fx.fx_independent_procurement
       WHERE offer_id=ANY(%s) AND expires_at>%s""",(ids,now)).fetchall()
    by_offer = {row["offer_id"]:row for row in declarations}
    domestic = by_offer.get(chosen.offer_id)
    if not domestic or domestic["receipt_id"] != receipt_id or domestic["source_digest"] != source_digest:
        return None
    disjoint_fields = ("procurement_group","settlement_group","pricing_group","contract_group","source_digest")
    if any(row[key].strip().upper() in ("", "UNKNOWN") for row in declarations for key in disjoint_fields):
        return None
    if not all(
        row["supplier_id"] != chosen.supplier_id and row["offer_id"] in by_offer
        and by_offer[row["offer_id"]]["exposure_currency"] == row["currency"]
        and by_offer[row["offer_id"]]["foreign_price_id"] == row["price_id"]
        and by_offer[row["offer_id"]]["foreign_observed_at"] == row["observed_at"]
        and by_offer[row["offer_id"]]["foreign_amount"] == row["amount"]
        and all(domestic[key] != by_offer[row["offer_id"]][key] for key in disjoint_fields)
        for row in foreign
    ):
        return None
    return _digest({"mixed":[
        {key:str(value) for key,value in by_offer[oid].items()}
        for oid in sorted({chosen.offer_id,*(row["offer_id"] for row in foreign)})
    ]})


def read_activated_price(conn, master_id, offers, now, prices):
    """Проверка заново в согласованном снимке запроса; нет записей или UPDATE."""
    from psycopg.errors import InsufficientPrivilege, UndefinedColumn, UndefinedTable

    available = conn.execute("""SELECT has_schema_privilege('fx','USAGE') AS usable,
      EXISTS (SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
               WHERE n.nspname='fx' AND c.relname='fx_publication_candidate') AS installed""").fetchone()
    if not available or not available["usable"] or not available["installed"]:
        return None
    try:
        # SAVEPOINT изолирует отказ ACL от выдачи остального каталога.
        with conn.transaction():
            state = conn.execute("""SELECT active_calculation_id,target_vector_digest FROM fx.fx_calculation_states
               WHERE master_product_id=%s AND sale_currency='RUB' AND state='CURRENT'""", (master_id,)).fetchone()
            if state is None:
                return None
            calc = state["active_calculation_id"]
            proof = _live_proof(conn,master_id,calc,now)
            if proof is None:
                return None
            chosen, price, versions, digest, receipt = proof
            independence = _independence_digest(conn,chosen,offers,now,receipt["id"],receipt["batch_digest"])
            if independence is None:
                return None
            digest = _digest({"scope_financial":digest,"independence":independence})
            actual = conn.execute("""SELECT scope_id,generation,incident_epoch,policy_id
               FROM fx.fx_context_scope_versions WHERE calculation_id=%s ORDER BY scope_id""", (calc,)).fetchall()
            if digest != state["target_vector_digest"] or [tuple(r.values()) for r in actual] != versions:
                return None
            active = (prices or {}).get(chosen.offer_id)
            if (not active or active.get("calculation_id") != calc or active["retail_price"] != price):
                return None
            return next(({**row,"retail_price":price,"price_status":"active"} for row in offers
                         if row["offer_id"]==chosen.offer_id), None)
    except (InsufficientPrivilege, UndefinedColumn, UndefinedTable):
        return None
