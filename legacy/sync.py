#!/usr/bin/env python3
"""Синхронизация данных OCS B2B API -> SQLite -> JSON для калькулятора на сайте.

Команды:
  check        проверить токен/доступ (категории, города, курсы)
  categories   обновить дерево категорий (--find СЛОВО — найти код категории по названию)
  products     цены и остатки по категориям из OCS_CATEGORIES
  content      характеристики товаров (для калькулятора/конфигуратора)
  export       собрать JSON-файлы для сайта
  all          всё сразу: categories + products + content + export
"""
import argparse
import datetime as dt
import fcntl
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path

from ocs_client import OcsClient, OcsError

log = logging.getLogger("ocs")
HERE = Path(__file__).resolve().parent

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories(
  code TEXT PRIMARY KEY, name TEXT, parent_code TEXT, is_leaf INTEGER, path TEXT,
  products_synced_at TEXT);
CREATE TABLE IF NOT EXISTS products(
  item_id TEXT PRIMARY KEY, part_number TEXT, producer TEXT, category TEXT,
  item_name TEXT, item_name_rus TEXT, product_name TEXT, condition TEXT,
  warranty TEXT, vat_percent REAL, country TEXT, catalog_path TEXT,
  weight_kg REAL, width_m REAL, height_m REAL, depth_m REAL, volume_m3 REAL,
  min_order_qty INTEGER, multiplicity INTEGER, units TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS ix_products_cat ON products(category);
CREATE TABLE IF NOT EXISTS prices(
  item_id TEXT, shipment_city TEXT,
  order_value REAL, order_cur TEXT, list_value REAL, list_cur TEXT,
  rrc_value REAL, rrc_cur TEXT, ric_value REAL, ric_cur TEXT,
  must_keep_rrc INTEGER, discount_b2b REAL, available_for_order INTEGER, updated_at TEXT,
  PRIMARY KEY(item_id, shipment_city));
CREATE TABLE IF NOT EXISTS stock(
  item_id TEXT, shipment_city TEXT, location TEXT, type TEXT, description TEXT,
  qty REAL, is_greater_than INTEGER, can_reserve INTEGER,
  departure_date TEXT, arrival_date TEXT, delivery_date TEXT,
  PRIMARY KEY(item_id, shipment_city, location));
CREATE TABLE IF NOT EXISTS properties(
  item_id TEXT, name TEXT, type TEXT, unit TEXT, value TEXT, description TEXT);
CREATE INDEX IF NOT EXISTS ix_prop_item ON properties(item_id);
CREATE TABLE IF NOT EXISTS content_state(item_id TEXT PRIMARY KEY, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS currencies(pair TEXT PRIMARY KEY, rate REAL, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS locations(
  shipment_city TEXT, location TEXT, name TEXT, reservation_available INTEGER, type TEXT,
  PRIMARY KEY(shipment_city, location));
"""


# ---------------------------------------------------------------- настройки
def load_env(path):
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def env_bool(name, default):
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "y", "да")


class Config:
    def __init__(self):
        e = os.environ.get
        self.api_key = e("OCS_API_KEY", "")
        self.base_url = e("OCS_BASE_URL", "https://connector.b2b.ocs.ru")
        self.city = e("OCS_SHIPMENT_CITY", "")
        self.categories = [c.strip() for c in e("OCS_CATEGORIES", "").split(",") if c.strip()]
        self.rate_limit = int(e("OCS_RATE_LIMIT_PER_HOUR", "200"))
        self.db_path = e("OCS_DB_PATH", str(HERE / "data" / "ocs.sqlite"))
        self.export_dir = e("OCS_EXPORT_DIR", str(HERE / "export"))
        self.price_field = e("OCS_PRICE_FIELD", "endUserWeb")  # endUserWeb | endUser | order | priceList
        self.include_missing = env_bool("OCS_INCLUDE_MISSING", False)
        self.include_sale = env_bool("OCS_INCLUDE_SALE", False)
        self.cats_per_request = int(e("OCS_CATEGORIES_PER_REQUEST", "3"))
        self.content_batch = int(e("OCS_CONTENT_BATCH", "50"))
        self.products_max_age_h = float(e("OCS_PRODUCTS_MAX_AGE_HOURS", "6"))
        self.content_max_age_d = float(e("OCS_CONTENT_MAX_AGE_DAYS", "14"))


# ---------------------------------------------------------------- утилиты
def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def lo(d):
    """Словарь с ключами в нижнем регистре: в документации регистр атрибутов плавает."""
    return {k.lower(): v for k, v in d.items()} if isinstance(d, dict) else {}


def chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def flatten(nodes, parent=None, path=()):
    for n in nodes or []:
        n = lo(n)
        children = n.get("children") or []
        p = path + (n.get("name") or "",)
        yield (n.get("category"), n.get("name"), parent, 0 if children else 1, " / ".join(p))
        yield from flatten(children, n.get("category"), p)


def connect(cfg):
    Path(cfg.db_path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(cfg.db_path)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def make_client(cfg):
    state = str(Path(cfg.db_path).parent / "rate_state.json")
    retries = int(os.environ.get("OCS_RETRIES", "4"))
    retry_base = float(os.environ.get("OCS_RETRY_BASE_SECONDS", "30"))
    return OcsClient(cfg.api_key, cfg.base_url, cfg.rate_limit, state,
                     retries=retries, retry_base_seconds=retry_base)


def require_city(cfg):
    if not cfg.city:
        sys.exit("Не задан OCS_SHIPMENT_CITY. Запустите `python3 sync.py check` — "
                 "он покажет допустимые города отгрузки.")


# ---------------------------------------------------------------- справочники
def sync_reference(client, db, cfg):
    tree = client.categories()
    rows = list(flatten(tree))
    with db:
        for code, name, parent, leaf, path in rows:
            db.execute(
                "INSERT INTO categories(code,name,parent_code,is_leaf,path) VALUES(?,?,?,?,?) "
                "ON CONFLICT(code) DO UPDATE SET name=excluded.name, parent_code=excluded.parent_code, "
                "is_leaf=excluded.is_leaf, path=excluded.path", (code, name, parent, leaf, path))
    log.info("Категорий: %d", len(rows))

    rates = client.currencies()
    with db:
        for r in rates:
            r = lo(r)
            if r.get("currencypair"):
                db.execute("INSERT OR REPLACE INTO currencies VALUES(?,?,?)",
                           (r["currencypair"], r.get("rate"), now()))
    log.info("Курсов валют: %d", len(rates))

    if cfg.city:
        locs = client.locations(cfg.city)
        with db:
            for x in locs:
                x = lo(x)
                db.execute("INSERT OR REPLACE INTO locations VALUES(?,?,?,?,?)",
                           (cfg.city, x.get("location"), x.get("name"),
                            int(bool(x.get("reservationavailable"))), x.get("type")))


def resolve_leaves(db, requested):
    """Коды из OCS_CATEGORIES -> листовые категории (родитель раскрывается в потомков)."""
    cats = {r[0]: (r[1], r[2], r[3]) for r in db.execute(
        "SELECT code, name, parent_code, is_leaf FROM categories")}
    children = {}
    for code, (_, parent, _) in cats.items():
        children.setdefault(parent, []).append(code)

    def leaves(code):
        if cats[code][2]:
            return [code]
        return [x for c in children.get(code, []) for x in leaves(c)]

    out = []
    if requested == ["all"] or requested == ["ALL"]:
        log.warning("OCS_CATEGORIES=all — это весь каталог OCS, на Raspberry Pi будет долго и тяжело")
        return [c for c, v in cats.items() if v[2]]
    for code in requested:
        if code not in cats:
            log.warning("Категория %s не найдена в дереве — пропускаю", code)
            continue
        out.extend(leaves(code))
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------- цены и остатки
def parse_item(it):
    it = lo(it)
    pr, pk, price = lo(it.get("product")), lo(it.get("packageinformation")), lo(it.get("price"))

    def money(key):
        m = lo(price.get(key))
        return m.get("value"), m.get("currency")

    product = (
        str(pr.get("itemid")), pr.get("partnumber"), pr.get("producer"), pr.get("category"),
        pr.get("itemname"), pr.get("itemnamerus"), pr.get("productname"), pr.get("condition"),
        None if pr.get("warranty") is None else str(pr.get("warranty")),
        pr.get("vatpercent"), pr.get("originalcountryisocode"),
        json.dumps(pr.get("catalogpath") or [], ensure_ascii=False),
        pk.get("weight"), pk.get("width"), pk.get("height"), pk.get("depth"), pk.get("volume"),
        pk.get("minorderquantity"), pk.get("multiplicity"), pk.get("units"), now())
    ov, oc = money("order")
    lv, lc = money("pricelist")
    rv, rc = money("enduser")
    wv, wc = money("enduserweb")
    price_row = (ov, oc, lv, lc, rv, rc, wv, wc,
                 int(bool(price.get("mustkeependuserprice"))), price.get("discountb2b"),
                 int(bool(it.get("isavailablefororder"))), now())
    stock = []
    for loc in it.get("locations") or []:
        loc = lo(loc)
        q = lo(loc.get("quantity"))
        stock.append((loc.get("location"), loc.get("type"), loc.get("description"),
                      q.get("value"), int(bool(q.get("isgreatthan"))), int(bool(loc.get("canreserve"))),
                      loc.get("departuredate"), loc.get("arrivaldate"), loc.get("deliverydate")))
    return product, price_row, stock


def sync_products(client, db, cfg, force=False):
    require_city(cfg)
    if not cfg.categories:
        sys.exit("Не задан OCS_CATEGORIES (коды категорий через запятую). "
                 "Найти код: python3 sync.py categories --find сервер")
    leaves = resolve_leaves(db, cfg.categories)
    if not leaves:
        sys.exit("По OCS_CATEGORIES не найдено ни одной категории. Сначала: python3 sync.py categories")

    fresh_after = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=cfg.products_max_age_h)
                   ).strftime("%Y-%m-%dT%H:%M:%SZ")
    todo = [c for c in leaves if force or not db.execute(
        "SELECT 1 FROM categories WHERE code=? AND products_synced_at>?", (c, fresh_after)).fetchone()]
    log.info("Листовых категорий: %d, к обновлению: %d", len(leaves), len(todo))

    flags = {"includeregular": True, "includesale": cfg.include_sale,
             "includeuncondition": False, "includemissing": cfg.include_missing,
             "withdescriptions": False}
    total = 0
    for batch in chunks(todo, max(cfg.cats_per_request, 1)):
        # Сначала полностью получаем и валидируем пакет в памяти. До этого момента
        # существующие цены/остатки и отметки свежести не изменяются.
        items = client.products_by_categories(batch, cfg.city, **flags)
        staged = []
        seen_ids = set()
        for it in items:
            product, price_row, stock = parse_item(it)
            item_id = product[0]
            if not item_id or item_id == "None":
                raise OcsError(200, f"Категории {batch}: товар без itemId; пакет отклонён")
            if item_id in seen_ids:
                raise OcsError(200, f"Категории {batch}: повтор itemId={item_id}; пакет отклонён")
            if product[3] not in batch:
                raise OcsError(200, f"Категории {batch}: товар {item_id} пришёл с неожиданной категорией {product[3]}")
            seen_ids.add(item_id)
            staged.append((product, price_row, stock))

        # Пустой ответ допустим для новой категории. Но если в БД уже были
        # товары, пустой ответ неоднозначен: не стираем данные без подтверждения.
        if not staged:
            q = ",".join("?" * len(batch))
            old_count = db.execute(f"SELECT COUNT(*) FROM products WHERE category IN ({q})", batch).fetchone()[0]
            if old_count:
                raise OcsError(200, f"Категории {batch}: API вернул 0 товаров при {old_count} ранее сохранённых; данные сохранены, требуется проверка")

        with db:
            q = ",".join("?" * len(batch))
            old = f"SELECT item_id FROM products WHERE category IN ({q})"
            db.execute(f"DELETE FROM stock WHERE shipment_city=? AND item_id IN ({old})", (cfg.city, *batch))
            db.execute(f"DELETE FROM prices WHERE shipment_city=? AND item_id IN ({old})", (cfg.city, *batch))
            for product, price_row, stock in staged:
                db.execute("INSERT OR REPLACE INTO products VALUES(" + ",".join("?" * 21) + ")", product)
                db.execute("INSERT OR REPLACE INTO prices VALUES(?,? ," + ",".join("?" * 12) + ")",
                           (product[0], cfg.city, *price_row))
                for row in stock:
                    db.execute("INSERT OR REPLACE INTO stock VALUES(?,? ," + ",".join("?" * 9) + ")",
                               (product[0], cfg.city, *row))
            db.executemany("UPDATE categories SET products_synced_at=? WHERE code=?",
                           [(now(), c) for c in batch])
        total += len(staged)
        log.info("Категории %s: товаров %d", ",".join(batch), len(staged))
    log.info("Товаров получено за запуск: %d", total)


# ---------------------------------------------------------------- характеристики
def sync_content(client, db, cfg, force=False):
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=cfg.content_max_age_d)
              ).strftime("%Y-%m-%dT%H:%M:%SZ")
    where = "" if force else "WHERE c.fetched_at IS NULL OR c.fetched_at < ?"
    args = () if force else (cutoff,)
    ids = [r[0] for r in db.execute(
        f"SELECT p.item_id FROM products p LEFT JOIN content_state c ON c.item_id=p.item_id {where}", args)]
    log.info("Товаров без свежих характеристик: %d", len(ids))
    for batch in chunks(ids, max(cfg.content_batch, 1)):
        result = client.content(batch)
        with db:
            for it in result:
                it = lo(it)
                iid = str(it.get("itemid"))
                db.execute("DELETE FROM properties WHERE item_id=?", (iid,))
                for p in it.get("properties") or []:
                    p = lo(p)
                    val = p.get("value")
                    db.execute("INSERT INTO properties VALUES(?,?,?,?,?,?)",
                               (iid, p.get("name"), p.get("type"), p.get("unit"),
                                None if val is None else str(val).strip(), p.get("description")))
            # помечаем и те, по кому контента нет, чтобы не запрашивать их каждый раз
            db.executemany("INSERT OR REPLACE INTO content_state VALUES(?,?)", [(i, now()) for i in batch])
        log.info("Характеристики: обработано %d товаров", len(batch))
    # Ссылки на картинки OCS меняются со временем (кешировать не рекомендуется), поэтому не храним.


# ---------------------------------------------------------------- экспорт для сайта
PRICE_COLS = {  # поле API -> (колонка значения, колонка валюты)
    "order": ("order_value", "order_cur"), "pricelist": ("list_value", "list_cur"),
    "enduser": ("rrc_value", "rrc_cur"), "enduserweb": ("ric_value", "ric_cur")}
PRICE_NAMES = {"order": "order", "pricelist": "priceList", "enduser": "endUser", "enduserweb": "endUserWeb"}
STOCK_NOW = {"ShipmentCity", "Local", "CO", "TransitCO", "InternalMovement"}


def to_rub(value, cur, rates):
    if value is None:
        return None
    cur = (cur or "").upper()
    if cur in ("RUR", "RUB"):
        return float(value)
    rate = rates.get(f"{cur}/RUB")
    return round(float(value) * rate, 2) if rate else None


def availability(stock_rows):
    """-> (статус, количество на складах, количество в транзите, 'и более')."""
    now_q = transit_q = 0.0
    more = call = False
    for typ, qty, gt in stock_rows:
        qty = qty or 0
        if typ in STOCK_NOW:
            now_q += qty
            more |= bool(gt)
            call |= (qty == 0 and bool(gt))
        elif typ == "OuterTransit":
            transit_q += qty
    if now_q > 0:
        return "in_stock", now_q, transit_q, more
    if call:
        return "call", 0, transit_q, True
    if transit_q > 0:
        return "transit", 0, transit_q, False
    return "none", 0, 0, False


def typed(value, typ):
    if value is None:
        return None
    t = (typ or "").lower()
    try:
        if t == "number":
            f = float(value.replace(",", "."))
            return int(f) if f.is_integer() else f
        if t == "boolean":
            return value.strip().lower() in ("true", "1", "да", "yes")
    except ValueError:
        pass
    return value


def atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def export(db, cfg):
    require_city(cfg)
    rates = {r[0]: r[1] for r in db.execute("SELECT pair, rate FROM currencies") if r[1]}
    want = cfg.price_field.lower()
    order = [want] + [k for k in ("enduserweb", "enduser") if k != want]  # запасные варианты
    if want not in PRICE_COLS:
        sys.exit("OCS_PRICE_FIELD должен быть: endUserWeb, endUser, order или priceList")

    props = {}
    for iid, name, typ, unit, val in db.execute("SELECT item_id,name,type,unit,value FROM properties"):
        props.setdefault(iid, []).append((name, typ, unit, val))
    stock = {}
    for iid, typ, qty, gt in db.execute(
            "SELECT item_id,type,qty,is_greater_than FROM stock WHERE shipment_city=?", (cfg.city,)):
        stock.setdefault(iid, []).append((typ, qty, gt))

    index, by_cat = [], {}
    cols = ("p.item_id,p.part_number,p.producer,p.category,p.item_name_rus,p.item_name,p.product_name,"
            "p.warranty,p.weight_kg,p.min_order_qty,p.multiplicity,p.units,"
            "pr.order_value,pr.order_cur,pr.list_value,pr.list_cur,pr.rrc_value,pr.rrc_cur,"
            "pr.ric_value,pr.ric_cur,pr.must_keep_rrc,pr.available_for_order")
    sql = (f"SELECT {cols} FROM products p LEFT JOIN prices pr "
           "ON pr.item_id=p.item_id AND pr.shipment_city=?")
    for r in db.execute(sql, (cfg.city,)):
        (iid, pn, producer, cat, name_rus, name, pname, warranty, weight, moq, mult, units,
         ov, oc, lv, lc, rv, rc, wv, wc, keep, avail) = r
        vals = {"order": (ov, oc), "pricelist": (lv, lc), "enduser": (rv, rc), "enduserweb": (wv, wc)}
        price_rub, used = None, None
        for key in order:
            price_rub = to_rub(*vals[key], rates)
            if price_rub:
                used = PRICE_NAMES[key]
                break
        status, now_q, tr_q, more = availability(stock.get(iid, []))
        specs, units_map = {}, {}
        for n, t, u, v in props.get(iid, []):
            if n and n not in specs:
                specs[n] = typed(v, t)
                if u:
                    units_map[n] = u
        by_cat.setdefault(cat, []).append({
            "id": iid, "pn": pn, "producer": producer, "category": cat,
            "name": name_rus or pname or name, "price": price_rub, "priceType": used,
            "mustKeepRrc": bool(keep), "availability": status,
            "qty": now_q, "qtyMore": more, "transitQty": tr_q, "canOrder": bool(avail),
            "warranty": warranty, "weightKg": weight, "minOrder": moq, "multiplicity": mult,
            "unit": units, "specs": specs, "specUnits": units_map})

    names = {r[0]: (r[1], r[2]) for r in db.execute("SELECT code,name,path FROM categories")}
    out = Path(cfg.export_dir)
    for cat, items in by_cat.items():
        items.sort(key=lambda x: (x["price"] is None, x["price"] or 0))
        atomic_write_json(out / "products" / f"{cat}.json", items)
        index.append({"code": cat, "name": names.get(cat, ("", ""))[0],
                      "path": names.get(cat, ("", ""))[1], "count": len(items),
                      "file": f"products/{cat}.json"})
    pub_rates = {k: v for k, v in rates.items() if k.endswith("/RUB")}
    atomic_write_json(out / "index.json", {
        "generatedAt": now(), "shipmentCity": cfg.city, "priceField": cfg.price_field,
        "rates": pub_rates, "categories": sorted(index, key=lambda x: x["path"])})
    log.info("Экспорт: %d категорий, %d товаров -> %s", len(index),
             sum(c["count"] for c in index), out)


# ---------------------------------------------------------------- команды
def cmd_check(client, db, cfg):
    cities = client.shipment_cities()
    print("Города отгрузки, доступные вашему аккаунту:", cities)
    if cfg.city and cities and cfg.city not in cities:
        print(f"ВНИМАНИЕ: OCS_SHIPMENT_CITY='{cfg.city}' нет в списке выше.")
    sync_reference(client, db, cfg)
    n = db.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
    print(f"Доступ работает. Категорий в дереве: {n}.")
    for pair, rate in db.execute("SELECT pair, rate FROM currencies"):
        print(f"  курс {pair}: {rate}")


def cmd_categories(client, db, cfg, find=None):
    sync_reference(client, db, cfg)
    if find:
        rows = [r for r in db.execute("SELECT code,is_leaf,path FROM categories ORDER BY path")
                if find.lower() in (r[2] or "").lower()]
        for code, leaf, path in rows:
            print(f"{code:<10} {'лист ' if leaf else 'ветка'}  {path}")
        if not rows:
            print("Ничего не найдено")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["check", "categories", "products", "content", "export", "all"])
    ap.add_argument("--find", help="для categories: подстрока в названии категории")
    ap.add_argument("--force", action="store_true", help="игнорировать «свежесть» данных")
    ap.add_argument("--env", default=str(HERE / ".env"))
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    load_env(a.env)
    cfg = Config()
    Path(cfg.db_path).parent.mkdir(parents=True, exist_ok=True)

    lock = open(Path(cfg.db_path).parent / "sync.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("Синхронизация уже запущена (sync.lock)")

    db = connect(cfg)
    try:
        if a.command == "export":
            export(db, cfg)
            return
        client = make_client(cfg)
        if a.command == "check":
            cmd_check(client, db, cfg)
        elif a.command == "categories":
            cmd_categories(client, db, cfg, a.find)
        elif a.command == "products":
            sync_reference(client, db, cfg)
            sync_products(client, db, cfg, a.force)
        elif a.command == "content":
            sync_content(client, db, cfg, a.force)
        elif a.command == "all":
            sync_reference(client, db, cfg)
            sync_products(client, db, cfg, a.force)
            sync_content(client, db, cfg, a.force)
            export(db, cfg)
    except OcsError as e:
        log.error("%s", e)
        if e.body:
            log.error("Ответ сервера: %s", e.body)
        sys.exit(1)
    finally:
        db.close()


if __name__ == "__main__":
    main()
