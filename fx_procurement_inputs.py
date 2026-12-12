"""Чтение связанных входов для будущей записи доказательства PURE_RUB.

Результат не удостоверяет происхождение и не предоставляет допуск Publisher.
"""


def load_rub_procurement_inputs(conn, offer_id, price_type, sync_run_id, history_id):
    """Отобрать текущую закупку, совпадающую с историей и профилем IDENTITY.

    Запуск синхронизации подтверждает поставщика и временной интервал, но
    текущая схема не связывает запись истории с запуском неизменяемой ссылкой.
    """
    if price_type not in {"order", "price_list"}:
        raise ValueError("invalid_procurement_price_type")
    return conn.execute("""
        SELECT p.id AS price_id, p.offer_id, sp.supplier_id, p.price_type,
               p.amount, p.currency, p.observed_at, h.id AS history_id,
               r.id AS sync_run_id, v.id AS profile_version_id,
               current_price.generation
          FROM public.supplier_offer_prices p
          JOIN public.supplier_offers o ON o.id=p.offer_id
          JOIN public.supplier_products sp ON sp.id=o.supplier_product_id
          JOIN public.suppliers s ON s.id=sp.supplier_id AND s.is_active AND s.reliability_score>0
          JOIN public.supplier_price_history h ON h.id=%s AND h.offer_id=p.offer_id
               AND h.price_type=p.price_type AND h.amount=p.amount AND h.currency=p.currency
               AND h.observed_at>=p.observed_at
          JOIN public.supplier_sync_runs r ON r.id=%s AND r.supplier_id=sp.supplier_id
               AND r.status='success' AND r.is_complete
               AND h.observed_at BETWEEN r.started_at AND r.finished_at
          JOIN fx.supplier_fx_profiles f ON f.supplier_id=sp.supplier_id AND f.currency=p.currency AND f.enabled
          JOIN fx.supplier_fx_profile_current c ON c.profile_id=f.id
          JOIN fx.supplier_fx_profile_versions v ON v.id=c.version_id AND v.profile_id=f.id
               AND v.supplier_id=sp.supplier_id AND v.currency=p.currency AND v.formula_type='IDENTITY'
               AND v.percent_adjustment=0 AND v.fixed_rub=0 AND v.exposure_kind='PURE_RUB'
               AND v.effective_from<=p.observed_at
          LEFT JOIN fx.fx_offer_price_current current_price ON current_price.offer_id=p.offer_id
               AND current_price.price_type=p.price_type AND current_price.legacy_price_id=p.id
         WHERE p.offer_id=%s AND p.price_type=%s AND p.currency='RUB'
           AND p.amount>0 AND p.amount<'Infinity'::numeric
           AND p.observed_at<=statement_timestamp()
           AND p.observed_at>statement_timestamp()-make_interval(secs=>v.ttl_seconds)
           AND sp.is_active AND o.available_for_order IS DISTINCT FROM false
    """, (history_id, sync_run_id, offer_id, price_type)).fetchone()
