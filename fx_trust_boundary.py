"""Одноразовый кандидат. Доверенный проверяющий владеет ключом и своими соединениями."""
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json

from db import require_test_target
from fx_batch_pricing import stage_batch_price
from fx_import_batch import import_pinned_api_batch
from fx_initial_admission import _evidence
from fx_scope_proof import activation_evidence, policy_vector


class Verifier:
    """Изолировать от SQL-клиентов. Наружу передаются только идентификаторы и результаты."""

    def __init__(self, login, key):
        require_test_target()
        self._login = login
        self._key = key

    def _open(self, role):
        conn = self._login(role)
        try:
            row = conn.execute("""SELECT session_user AS actor,current_user AS principal,
                current_database() AS db,current_setting('transaction_isolation') AS isolation,
                rolsuper,rolbypassrls FROM pg_roles WHERE rolname=session_user""").fetchone()
            if (row["actor"] != "fx_initial_"+role or row["principal"] != row["actor"]
                    or row["db"] != "itprovision_test" or row["isolation"] != "read committed"
                    or row["rolsuper"] or row["rolbypassrls"] or conn.autocommit):
                raise ValueError("unexpected principal")
            conn.execute("SET LOCAL search_path=pg_catalog,public")
            conn.execute("SET LOCAL TIME ZONE 'UTC'")
            if role != "import":
                conn.execute("SELECT fx.tb_lock()")
            return conn
        except BaseException:
            conn.close()
            raise

    def _seal(self, conn, payload):
        prefix = conn.execute("""SELECT session_user::text||':'||pg_current_xact_id()::text||':' AS prefix""").fetchone()
        body = json.dumps(payload, sort_keys=True, default=str, allow_nan=False, separators=(",", ":"))
        return body, hmac.digest(self._key, (prefix["prefix"]+body).encode(), "sha256")

    def _permit(self, conn, operation, target):
        body, mac = self._seal(conn, dict(op=operation, target=target))
        conn.execute("""SELECT set_config('itprovision.operation',%s,true),
                               set_config('itprovision.signature',%s,true)""", (body, mac.hex()))

    def ingest(self, payload, city):
        digest = sha256(payload).hexdigest()
        with self._open("import") as conn:
            if not conn.execute("""SELECT 1 FROM fx.fx_batch_sources
                   WHERE digest=%s AND city=%s AND accepted""", (digest,city)).fetchone():
                raise ValueError("unapproved source")
            self._permit(conn,"import",digest)
            return import_pinned_api_batch(lambda: payload,city,batch_connection=conn)

    def stage(self, master):
        with self._open("pricing") as conn:
            self._permit(conn,"pricing",master)
            return stage_batch_price(master,locked_connection=conn)

    def admission(self, op, scope, calc=None, *, expires=None, attempt=None):
        if op not in ("prepare","approve","execute"):
            raise ValueError("unknown operation")
        with self._open("admin" if op=="approve" else "service") as conn:
            now = datetime.now(timezone.utc)
            proof = _evidence(conn,scope,calc,now)
            if not proof:
                return None
            evidence = conn.execute("""SELECT s.id scope_id,s.scope_type,s.master_product_id,s.supplier_id,
                s.currency,c.policy_id,to_jsonb(c) coverage,fx.initial_control_digest(s.id) control
                FROM fx.fx_scopes s JOIN fx.fx_initial_coverage c ON c.scope_id=s.id
                WHERE s.id=%s""",(scope,)).fetchone()
            evidence["proof"] = proof[1]
            if calc is not None:
                details = conn.execute("""SELECT ctx.calculation_id,ctx.supplier_id,ctx.offer_id,ctx.input_digest,
                  ctx.dependency_digest,ctx.tax_basis_digest,ctx.rule_digest,ctx.retail_price,r.id receipt_id,
                  r.generation,r.payload_digest,r.profile_version_id,r.observed_at,r.raw_amount,r.sync_run_id,
                  r.original_currency,src.digest source_digest
                  FROM fx.fx_calculation_contexts ctx JOIN fx.fx_procurement_receipts r
                  ON r.procurement_snapshot_id=ctx.procurement_snapshot_id
                  JOIN fx.fx_batch_imports b ON b.run_id=r.sync_run_id
                  JOIN fx.fx_batch_sources src ON src.digest=b.digest AND src.accepted
                  WHERE ctx.calculation_id=%s""",(calc,)).fetchone()
                if not details:
                    return None
                scopes = conn.execute("""SELECT s.*,r.generation,r.incident_epoch,r.policy_id,r.state
                    FROM fx.fx_scopes s JOIN fx.fx_risk_states r ON r.scope_id=s.id
                    WHERE s.scope_type='GLOBAL' OR s.scope_type='CURRENCY' AND s.currency='RUB'
                    OR s.scope_type='SUPPLIER' AND s.supplier_id=%s
                    OR s.scope_type='SUPPLIER_CURRENCY' AND s.supplier_id=%s AND s.currency='RUB'
                    OR s.id=%s ORDER BY s.id""",(details["supplier_id"],details["supplier_id"],scope)).fetchall()
                vector, members = policy_vector(conn,details["supplier_id"],scopes)
                evidence.update(calculation=details, scopes=scopes, policy_versions=members,
                                slots=vector.members, values=vector.values)
            seal = self._seal(conn,dict(op=op,attempt=attempt,expires=expires,evidence=evidence))
            return conn.execute("SELECT fx.tb_admit(%s,%s) result",seal).fetchone()["result"]

    def activate(self, master, calc):
        with self._open("activator") as conn:
            evidence = activation_evidence(conn,master,calc,datetime.now(timezone.utc))
            if not evidence:
                return False
            chosen, price, versions, digest = evidence
            seal = self._seal(conn,dict(op="activate",master=master,calc=calc,offer=chosen.offer_id,
                                       price=price,versions=versions,digest=digest))
            return conn.execute("SELECT fx.tb_activate(%s,%s) ok",seal).fetchone()["ok"]
