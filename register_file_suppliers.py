"""Регистрация файловых поставщиков (релиз 0.7.0, ADR-020).

Создаёт или обновляет в реестре поставщиков с `adapter_code=file_price`:
профиль прайс-файла, каталог прайсов, город отгрузки и источник курса валют.

    python register_file_suppliers.py --price-dir /data/prices
    python register_file_suppliers.py --price-dir /data/prices --interval 60 --enable

Курсы валют задаются для каждого поставщика отдельно: вручную (`--rates`) или
с доверенного сайта Центрального банка РФ (`--rate-source cbr`).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from db import connect, jsonb
from price_sources import PROFILES
from supplier_registry import save_sync_settings

DEFAULT_SUPPLIERS = ("3logic", "softtroni", "h3c", "servers_stock")


def _rates_from_file(path: str) -> dict:
    """Курсы из JSON: {\"softtroni\": {\"USD\": 85.1293, ...}} или {\"USD\": 85.1293}."""
    target = Path(path)
    if not target.is_file():
        raise SystemExit(f"Файл курсов не найден: {target}")
    payload = json.loads(target.read_text(encoding="utf-8"))
    known = {code for code, value in payload.items() if isinstance(value, dict) and code in PROFILES}
    if known:
        return {code: payload[code] for code in known}
    return {"softtroni": payload}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Регистрация файловых поставщиков")
    parser.add_argument("--price-dir", default=os.getenv("ITPROVISION_PRICE_DIR", "/data/prices"),
                        help="каталог с прайс-файлами")
    parser.add_argument("--only", default="", help="через запятую: профили для регистрации")
    parser.add_argument("--rates", default="", help="JSON-файл с курсами по поставщикам")
    parser.add_argument("--rate-source", default="",
                        choices=("", "manual", "cbr", "json", "auto"),
                        help="источник курса; по умолчанию manual, у SoftTroni — cbr")
    parser.add_argument("--interval", type=int, default=0,
                        help="интервал расписания в минутах; 0 — ручной запуск")
    parser.add_argument("--timezone", default="Asia/Novosibirsk")
    parser.add_argument("--enable", action="store_true", help="включить расписание")
    parser.add_argument("--environment", default=os.getenv("ITPROVISION_ENVIRONMENT", "production"))
    args = parser.parse_args(argv)

    selected = [item.strip() for item in args.only.split(",") if item.strip()] or list(DEFAULT_SUPPLIERS)
    unknown = [code for code in selected if code not in PROFILES]
    if unknown:
        raise SystemExit(f"Неизвестные профили: {', '.join(unknown)}. "
                         f"Доступные: {', '.join(sorted(PROFILES))}")
    rates_by_supplier = _rates_from_file(args.rates) if args.rates else {}

    created = 0
    for code in selected:
        profile = PROFILES[code]
        supplier_rates = rates_by_supplier.get(profile.supplier_code, {})
        rate_source = args.rate_source or ("cbr" if profile.supplier_code == "softtroni" else "manual")
        config = {
            "profile": profile.code,
            "price_dir": args.price_dir,
            "shipment_city": "Москва",
            "rate_source": rate_source,
            "rates": supplier_rates or {},
        }
        if rate_source == "json" and not args.rates:
            raise SystemExit("Для источника курсов json нужен файл --rates")
        with connect() as conn:
            row = conn.execute("""INSERT INTO suppliers
              (code,name,adapter_code,environment,is_active,operational_status,config)
              VALUES (%s,%s,'file_price',%s,TRUE,'active',%s)
              ON CONFLICT(code) DO UPDATE SET name=EXCLUDED.name, adapter_code=EXCLUDED.adapter_code,
                config=EXCLUDED.config, updated_at=now() RETURNING id,code""",
                (profile.supplier_code, profile.supplier_name, args.environment,
                 jsonb(config))).fetchone()
        if args.interval:
            save_sync_settings(row["id"], schedule_mode="INTERVAL", interval_minutes=args.interval,
                               timezone=args.timezone, enabled=bool(args.enable))
        else:
            save_sync_settings(row["id"], schedule_mode="MANUAL", timezone=args.timezone)
        created += 1
        print(f"Поставщик {profile.supplier_code} зарегистрирован: профиль {profile.code},",
              f" прайсы {args.price_dir}, курсы {rate_source}")
    print(f"Готово: {created} поставщик(ов)")
    return 0


if __name__ == "__main__":
    sys.exit(main())