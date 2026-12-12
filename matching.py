"""Консервативное сопоставление карточек поставщиков с master_products.

Алгоритм детерминированный, не использует внешние API и не объединяет записи
по одному лишь названию. Неоднозначные случаи отправляются на ручную проверку.
"""
from __future__ import annotations
import re
from difflib import SequenceMatcher
from decimal import Decimal
from normalizer import clean_text

def _db():
    from db import connect, jsonb
    return connect, jsonb

ALGORITHM_VERSION = "0.4.1"
AUTO_THRESHOLD = Decimal("0.98000")
REVIEW_THRESHOLD = Decimal("0.85000")
MIN_MARGIN = Decimal("0.03000")


def normalize(value):
    if value is None:
        return None
    value = clean_text(value).casefold()
    value = re.sub(r"[^\w]+", "", value, flags=re.UNICODE)
    return value or None


def valid_gtin(value):
    """Проверяет длину и контрольную цифру GTIN-8/12/13/14."""
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) not in (8, 12, 13, 14) or digits != str(value or "").strip():
        return False
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(ch) * (3 if (len(body) - i) % 2 else 1) for i, ch in enumerate(body))
    return (10 - total % 10) % 10 == check


def _sim(a, b):
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def evaluate_candidate(source, candidate):
    """Возвращает score/features. Candidate уже должен быть из другого поставщика."""
    s_gtin = source.get("gtin") if valid_gtin(source.get("gtin")) else None
    c_gtin = candidate.get("gtin") if valid_gtin(candidate.get("gtin")) else None
    s_brand, c_brand = normalize(source.get("brand")), normalize(candidate.get("brand"))
    s_mpn, c_mpn = normalize(source.get("mpn")), normalize(candidate.get("mpn"))
    s_model = s_mpn or normalize(source.get("product_name"))
    c_model = c_mpn or normalize(candidate.get("model")) or normalize(candidate.get("mpn"))
    s_name = normalize(source.get("localized_name") or source.get("name") or source.get("product_name"))
    c_name = normalize(candidate.get("canonical_name"))
    brand_equal = bool(s_brand and c_brand and s_brand == c_brand)
    brand_conflict = bool(s_brand and c_brand and s_brand != c_brand)
    mpn_equal = bool(s_mpn and c_mpn and s_mpn == c_mpn)
    model_equal = bool(s_model and c_model and s_model == c_model)
    gtin_equal = bool(s_gtin and c_gtin and s_gtin == c_gtin)
    gtin_conflict = bool(s_gtin and c_gtin and s_gtin != c_gtin)
    name_similarity = _sim(s_name, c_name)
    features = {"gtin_equal": gtin_equal, "gtin_conflict": gtin_conflict,
                "mpn_equal": mpn_equal, "model_equal": model_equal,
                "brand_equal": brand_equal, "brand_conflict": brand_conflict,
                "name_similarity": round(name_similarity, 5)}

    if gtin_equal:
        mpn_conflict = bool(s_mpn and c_mpn and s_mpn != c_mpn)
        features["mpn_conflict"] = mpn_conflict
        if brand_conflict or mpn_conflict:
            return Decimal("0.90000"), features, "gtin_exact_identifier_conflict_review"
        return Decimal("0.99500"), features, "gtin_exact"
    score, method = _score_without_gtin(features, name_similarity)
    if gtin_conflict and score >= REVIEW_THRESHOLD:
        return Decimal("0.90000"), features, "gtin_conflict_review"
    return score, features, method


def _score_without_gtin(features, name_similarity):
    """Прежние правила без GTIN; конфликт GTIN относится к правдоподобному кандидату."""
    mpn_equal = features["mpn_equal"]
    model_equal = features["model_equal"]
    brand_equal = features["brand_equal"]
    brand_conflict = features["brand_conflict"]
    if mpn_equal:
        if brand_conflict:
            return Decimal("0.88000"), "mpn_exact_brand_conflict_review"
        if brand_equal:
            return Decimal("0.99000"), "mpn_brand_exact"
        return Decimal("0.90000"), "mpn_exact_brand_missing_review"
    if model_equal and brand_equal:
        return Decimal("0.98500"), "brand_model_exact"
    if brand_equal and name_similarity >= 0.92:
        return Decimal("0.90000"), "brand_name_similarity_review"
    if name_similarity >= 0.96:
        return Decimal("0.85000"), "name_similarity_review"
    return Decimal(str(round(min(0.84999, name_similarity * 0.84), 5))), "weak_similarity"


def _write_decision(conn, source_id, master_id, status, confidence, method, features, explanation, actor="system"):
    _, jsonb = _db()
    conn.execute("""INSERT INTO product_match_decisions
      (supplier_product_id,master_product_id,status,confidence,method,features,algorithm_version,explanation,decided_by)
      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
      ON CONFLICT(supplier_product_id) DO UPDATE SET master_product_id=EXCLUDED.master_product_id,
      status=EXCLUDED.status,confidence=EXCLUDED.confidence,method=EXCLUDED.method,features=EXCLUDED.features,
      algorithm_version=EXCLUDED.algorithm_version,explanation=EXCLUDED.explanation,decided_by=EXCLUDED.decided_by,
      updated_at=now()""", (source_id, master_id, status, confidence, method, jsonb(features), ALGORITHM_VERSION, explanation, actor))
    conn.execute("""INSERT INTO product_match_events
      (supplier_product_id,master_product_id,event_type,status,confidence,method,features,explanation,actor,algorithm_version)
      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
      (source_id, master_id, "decision", status, confidence, method, jsonb(features), explanation, actor, ALGORITHM_VERSION))


def run_matching(*, limit=None, recheck_reviews=False):
    """Обрабатывает новые карточки. Нет кандидатов -> создаёт отдельный master.

    Карточки review не меняются при повторном запуске, если recheck_reviews=False.
    """
    summary = {"processed": 0, "new_master": 0, "auto_matched": 0, "review": 0, "unmatched": 0}
    connect, jsonb = _db()
    with connect() as conn:
        where = "sp.master_product_id IS NULL AND (d.id IS NULL OR (%s AND d.status='review'))"
        params = [bool(recheck_reviews)]
        sql = f"""SELECT sp.*, s.code AS supplier_code FROM supplier_products sp
          JOIN suppliers s ON s.id=sp.supplier_id
          LEFT JOIN product_match_decisions d ON d.supplier_product_id=sp.id
          WHERE {where} AND sp.is_active=TRUE AND s.is_active=TRUE ORDER BY sp.id"""
        if limit is not None:
            sql += " LIMIT %s"; params.append(int(limit))
        sources = conn.execute(sql + " FOR UPDATE OF sp", params).fetchall()
        for source in sources:
            # Кандидаты, уже связанные с карточками этого же поставщика, исключаются:
            # повторяющиеся/похожие SKU одного фида не должны схлопываться автоматически.
            masters = conn.execute("""SELECT mp.* FROM master_products mp
              WHERE NOT EXISTS (SELECT 1 FROM supplier_products same_supplier
                WHERE same_supplier.master_product_id=mp.id AND same_supplier.supplier_id=%s)
              AND (EXISTS (SELECT 1 FROM supplier_products other_supplier
                WHERE other_supplier.master_product_id=mp.id AND other_supplier.supplier_id <> %s)
                OR NOT EXISTS (SELECT 1 FROM supplier_products any_supplier WHERE any_supplier.master_product_id=mp.id))
              ORDER BY mp.id""", (source["supplier_id"], source["supplier_id"])).fetchall()
            scored = []
            src = dict(source)
            for master in masters:
                candidate = dict(master)
                score, features, method = evaluate_candidate(src, candidate)
                if score > 0:
                    scored.append((score, master, features, method))
            scored.sort(key=lambda x: (x[0], -int(x[1]["id"])), reverse=True)
            top = scored[0] if scored else None
            margin = (top[0] - scored[1][0]) if top and len(scored) > 1 else Decimal("1")
            summary["processed"] += 1
            if top and top[0] >= AUTO_THRESHOLD and margin >= MIN_MARGIN:
                score, master, features, method = top
                conn.execute("UPDATE supplier_products SET master_product_id=%s WHERE id=%s", (master["id"], source["id"]))
                _write_decision(conn, source["id"], master["id"], "auto_matched", score, method,
                    {**features, "candidate_margin": str(margin)}, "Высокая уверенность: подтверждены независимые идентификаторы.")
                summary["auto_matched"] += 1
            elif top and top[0] >= REVIEW_THRESHOLD:
                score, master, features, method = top
                explanation = "Требуется ручная проверка: недостаточная уверенность или близкие кандидаты."
                if margin < MIN_MARGIN:
                    method = "ambiguous_top_candidates"
                    features = {**features, "candidate_margin": str(margin), "second_candidate_id": scored[1][1]["id"]}
                _write_decision(conn, source["id"], master["id"], "review", score, method, features, explanation)
                summary["review"] += 1
            else:
                # Новая каноническая карточка. Это не означает, что она опубликована.
                cur = conn.execute("""INSERT INTO master_products(gtin,brand,model,mpn,canonical_name,
                  normalized_gtin,normalized_brand,normalized_model,normalized_mpn)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                  (source["gtin"], source["brand"], source["mpn"], source["mpn"],
                   source["localized_name"] or source["name"] or source["product_name"],
                   source["gtin"] if valid_gtin(source["gtin"]) else None,
                   normalize(source["brand"]), normalize(source["mpn"]), normalize(source["mpn"])))
                mid = cur.fetchone()["id"]
                conn.execute("UPDATE supplier_products SET master_product_id=%s WHERE id=%s", (mid, source["id"]))
                _write_decision(conn, source["id"], mid, "new_master", Decimal("0"), "no_confident_candidate", {},
                    "Совпадение не найдено; создана отдельная мастер-карточка для последующего сопоставления.")
                summary["new_master"] += 1
    return summary


def set_manual_match(supplier_product_id: int, master_product_id: int, *, actor="admin", explanation="Подтверждено оператором"):
    """Ручное подтверждение/переназначение связи с защитой от дубля поставщика."""
    connect, _ = _db()
    with connect() as conn:
        source = conn.execute("SELECT id,supplier_id FROM supplier_products WHERE id=%s FOR UPDATE", (supplier_product_id,)).fetchone()
        master = conn.execute("SELECT id FROM master_products WHERE id=%s FOR UPDATE", (master_product_id,)).fetchone()
        if not source or not master:
            raise ValueError("Карточка поставщика или master product не найдены")
        duplicate = conn.execute("""SELECT 1 FROM supplier_products WHERE supplier_id=%s
          AND master_product_id=%s AND id<>%s""", (source["supplier_id"], master_product_id, supplier_product_id)).fetchone()
        if duplicate:
            raise ValueError("В master product уже привязана карточка этого поставщика")
        conn.execute("UPDATE supplier_products SET master_product_id=%s WHERE id=%s", (master_product_id, supplier_product_id))
        _write_decision(conn, supplier_product_id, master_product_id, "manual", Decimal("1"), "manual_operator",
            {"operator_confirmed": True}, explanation, actor)
    return {"supplier_product_id": supplier_product_id, "master_product_id": master_product_id, "status": "manual"}
