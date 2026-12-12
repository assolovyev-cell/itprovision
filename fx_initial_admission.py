"""Подготовка и повторная проверка INITIAL_ADMISSION под отдельным principal."""
from datetime import datetime, timezone

from fx_scope_proof import live_financial_proof, policy_vector
from fx_writer_context_candidate import _digest


def _evidence(conn, scope_id, calculation_id, now):
    row = conn.execute("""SELECT s.*,c.policy_id,c.coverage_digest
        FROM fx.fx_scopes s JOIN fx.fx_initial_coverage c ON c.scope_id=s.id AND c.scope_type=s.scope_type
        WHERE s.id=%s AND c.expires_at>%s""",(scope_id,now)).fetchone()
    if row is None:
        return None
    if row["scope_type"] != "PRODUCT":
        if calculation_id is not None:
            return None
        # Широкое покрытие — самостоятельная аттестация контролей, без product receipt.
        digest = conn.execute("SELECT fx.initial_control_digest(%s) AS version",(scope_id,)).fetchone()["version"]
        return row["policy_id"], _digest({"scope":scope_id,"coverage":row["coverage_digest"],"controls":digest})
    if calculation_id is None:
        return None
    financial = live_financial_proof(conn,row["master_product_id"],calculation_id,now)
    if financial is None:
        return None
    chosen, _, proof, receipt = financial
    candidates = conn.execute("""
        SELECT s.id,s.scope_type,s.supplier_id,s.currency,st.policy_id,st.generation,st.incident_epoch
          FROM fx.fx_scopes s JOIN fx.fx_risk_states st ON st.scope_id=s.id
          JOIN fx.fx_risk_policy_current c ON c.scope_id=s.id AND c.policy_id=st.policy_id
         WHERE s.scope_type='GLOBAL' OR s.scope_type='CURRENCY' AND s.currency='RUB'
           OR s.scope_type='SUPPLIER' AND s.supplier_id=%s
           OR s.scope_type='SUPPLIER_CURRENCY' AND s.supplier_id=%s AND s.currency='RUB'
           OR s.id=%s ORDER BY s.id
    """,(chosen.supplier_id,chosen.supplier_id,scope_id)).fetchall()
    if len(candidates)!=5:
        return None
    vector = policy_vector(conn,chosen.supplier_id,candidates)
    if vector is None:
        return None
    resolved, members = vector
    return row["policy_id"], _digest({"scope":scope_id,"coverage":row["coverage_digest"],
        "calc":calculation_id,"financial":proof,"receipt":receipt["id"],"policy":resolved.diagnostic_digest,
        "members":members,"states":[(r["id"],r["policy_id"],r["generation"],r["incident_epoch"]) for r in candidates]})


def prepare(conn, scope_id, expires, *, calculation_id=None):
    evidence = _evidence(conn,scope_id,calculation_id,datetime.now(timezone.utc))
    if evidence is None:
        return None
    policy_id,digest = evidence
    if conn.execute("SELECT fx.prepare_initial_admission(%s,%s,%s,%s) AS ok",
                    (scope_id,policy_id,digest,expires)).fetchone()["ok"]:
        return digest
    return None


def execute(conn, scope_id, *, calculation_id=None):
    # Доказательство и SQL CAS выполняются в одной транзакции.
    # SHARE locks предотвращают незаметную смену сверенных входов.
    conn.execute("SELECT fx.lock_initial_inputs()")
    evidence = _evidence(conn,scope_id,calculation_id,datetime.now(timezone.utc))
    return evidence is not None and conn.execute("SELECT fx.execute_initial_admission(%s,%s) AS ok",
                                                (scope_id,evidence[1])).fetchone()["ok"]
