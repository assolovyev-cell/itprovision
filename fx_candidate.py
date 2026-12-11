"""FX schema candidate entry point for the pinned disposable integration cluster."""
from hashlib import sha256
import os

from db import ROOT, connect, migration_lock, migration_payloads, require_test_target
from finance_profiles import FINANCE_VERSION
from fx_controls import resolve_vector

FOLDER = ROOT / "G1-MIG-01/candidates/fx"
FILES = ("011_fx_registry.sql", "012_fx_provenance.sql", "013_fx_risk_queue.sql")
MANIFEST_HASH = "7ec8d46f2fb5140d55092e7b0bca70d3a824244db6400b28a54cea966d3f11ee"


def payloads():
    manifest = (FOLDER / "SHA256SUMS.txt").read_bytes()
    if sha256(manifest).hexdigest() != MANIFEST_HASH:
        raise RuntimeError("FX candidate manifest mismatch")
    entries = dict((name, digest) for digest, name in map(str.split, manifest.decode().splitlines()))
    if set(entries) != set(FILES):
        raise RuntimeError("FX candidate inventory mismatch")
    result = []
    for name in FILES:
        raw = (FOLDER / name).read_bytes()
        if sha256(raw).hexdigest() != entries[name]:
            raise RuntimeError("FX candidate payload mismatch")
        result.append((name, raw.decode()))
    return tuple(result)


def apply_candidate():
    require_test_target()
    if os.getenv("ITPROVISION_FX_CANDIDATE_SHA256") != MANIFEST_HASH:
        raise RuntimeError("FX candidate approval hash required")
    revisions = payloads()
    with connect(purpose="integration") as conn:
        migration_lock(conn)
        actual = {r["version"] for r in conn.execute("SELECT version FROM public.schema_migrations").fetchall()}
        if actual != set(migration_payloads()) | {FINANCE_VERSION}:
            raise RuntimeError("FX candidate requires the exact finance baseline ledger")
        if conn.execute("SELECT to_regnamespace('fx') IS NOT NULL AS present").fetchone()["present"]:
            raise RuntimeError("FX candidate requires a pristine fx namespace")
        for version, content in revisions:
            conn.execute(content)
            conn.execute("INSERT INTO public.schema_migrations(version) VALUES (%s)", (version,))


def store_candidate_vector(conn, supplier_id, currency, versions):
    """Only for the test writer. Resolves inputs again before persisting diagnostic evidence."""
    from psycopg.types.json import Jsonb as jsonb
    vector = resolve_vector(supplier_id, currency, versions)
    conn.execute("""INSERT INTO fx.fx_resolved_vector_candidates
      (digest,supplier_id,currency,members,resolved_values,origins)
      VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(digest) DO NOTHING""",
      (vector.diagnostic_digest, supplier_id, currency, jsonb(vector.members),
       jsonb(vector.values, dumps=_decimal_json), jsonb(vector.origins)))
    return vector


def _decimal_json(value):
    import json
    from decimal import Decimal
    def encode(item):
        if isinstance(item, Decimal):
            return str(item)
        raise TypeError(type(item).__name__)
    return json.dumps(value, default=encode, allow_nan=False)


def block_scope(conn, scope_id, generation, epoch, event_digest, actor):
    """Atomic incident CAS. A stale or replayed request cannot advance a scope twice."""
    row = conn.execute("""SELECT generation,incident_epoch,policy_id FROM fx.fx_risk_states
      WHERE scope_id=%s FOR UPDATE""", (scope_id,)).fetchone()
    if not row or (row["generation"], row["incident_epoch"]) != (generation, epoch):
        return False
    event = conn.execute("""INSERT INTO fx.fx_risk_events
      (scope_id,generation,incident_epoch,policy_id,event_type,reason_codes,event_key,actor)
      VALUES (%s,%s,%s,%s,'BLOCK',ARRAY['FX_PROOF_REVOKED'],%s,%s)
      ON CONFLICT(event_key) DO NOTHING RETURNING id""",
      (scope_id, generation + 1, epoch + 1, row["policy_id"], event_digest, actor)).fetchone()
    if not event:
        return False
    conn.execute("""UPDATE fx.fx_risk_states SET generation=%s,incident_epoch=%s,state='BLOCKED',
      reason_codes=ARRAY['FX_PROOF_REVOKED'],preview_digest=NULL,updated_at=now() WHERE scope_id=%s""",
      (generation + 1, epoch + 1, scope_id))
    return True
