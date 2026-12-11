"""Supplier-scoped normalization. Symbols have no global stock meaning."""
from dataclasses import dataclass
from decimal import Decimal
import re

from normalizer import clean_text, parse_decimal

STATES = {"available", "reserved", "transit", "absent", "unknown"}
LEVELS = {"minimal", "limited", "sufficient", "many"}
COLUMN_TYPES = {
    "3logic": {"availability": "warehouse"},
    "servers_stock": {"stock": "warehouse", "transit": "transit"},
}
COLUMN_TYPES["h3c"] = {"qty": "warehouse"}
COLUMN_TYPES["softtroni"] = {
    f"{warehouse}.{column}": location_type
    for warehouse in ("msk", "nsk", "kras-221", "kras-256", "omsk", "vladivostok", "barnaul")
    for column, location_type in (("free", "warehouse"), ("reserve", "reserved"))
}
COLUMN_TYPES["softtroni"].update({
    f"{warehouse}.transit": "transit" for warehouse in ("msk", "msk-remote", "nsk")
})
DEFAULTS = {
    "3logic": {"availability": {
        "есть": ("available", None), "резерв": ("reserved", None),
        "нет": ("absent", None), "-": ("absent", None),
    }},
    "servers_stock": {
        "stock": {"**": ("available", None), "-": ("absent", None), "нет": ("absent", None)},
        "transit": {marker: ("transit", None) for marker in ("*", "**", "***")},
    },
}


@dataclass(frozen=True)
class Availability:
    raw: str | None
    status: str
    quantity_kind: str
    quantity: Decimal | None
    level: str | None
    location_type: str
    profile_version: str

    def evidence(self):
        return {"raw": self.raw, "status": self.status, "quantity_kind": self.quantity_kind,
                "level": self.level, "location_type": self.location_type,
                "profile_version": self.profile_version}


def observation(raw, location_type, version, *, quantity=None, lower_bound=False, can_reserve=None):
    if quantity is None:
        status = "unknown"
    elif quantity == 0:
        status = "absent"
    elif location_type in {"reserved", "transit"}:
        status = location_type
    else:
        status = "reserved" if can_reserve is False else "available"
    kind = "unknown" if quantity is None else "lower_bound" if lower_bound else "exact"
    return Availability(raw, status, kind, quantity, None, location_type, version)


def validate_profile(profile, config):
    if not isinstance(config, dict) or set(config) != {"version", "columns"}:
        raise ValueError("Требуются version и columns")
    version, columns = config["version"], config["columns"]
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", version) or version == "builtin-1":
        raise ValueError("Некорректная версия словаря")
    supported = COLUMN_TYPES.get(profile, {})
    if not isinstance(columns, dict) or not columns or not columns.keys() <= supported.keys():
        raise ValueError("Неизвестный столбец для профиля")
    for column, tokens in columns.items():
        validate_dictionary(tokens, supported[column])


def validate_dictionary(tokens, location_type):
    if not isinstance(tokens, dict) or len(tokens) > 64:
        raise ValueError("Некорректный словарь столбца")
    for token, rule in tokens.items():
        if not isinstance(token, str) or len(token) > 40 or token != clean_text(token).casefold():
            raise ValueError("Обозначения должны быть нормализованы")
        if not isinstance(rule, list) or len(rule) != 2 or not isinstance(rule[0], str) or rule[0] not in STATES:
            raise ValueError("Некорректное правило наличия")
        status, level = rule
        if (level is not None and (not isinstance(level, str) or level not in LEVELS or status != "available")
                or status == "available" and location_type != "warehouse"):
            raise ValueError("Недопустимый статус или уровень")


def normalize_availability(raw, profile, column, config=None):
    location_type = COLUMN_TYPES[profile][column]
    custom = (config or {}).get("columns", {})
    dictionary = custom.get(column, DEFAULTS.get(profile, {}).get(column, {}))
    version = config["version"] if column in custom else "builtin-1"
    return interpret_availability(raw, location_type, version, dictionary)


def interpret_availability(raw, location_type, version, dictionary, *, number_parser=parse_decimal):
    key = clean_text(raw).casefold()
    if raw is None:
        return observation(raw, location_type, version)
    if key in dictionary:
        status, level = dictionary[key]
        return Availability(raw, status, "qualitative" if status == "available" else "unknown",
                            None, level, location_type, version)
    # A numerical cell is interpreted only within a declared stock column.
    bound = re.match(r"^(?:>=|>|≥)", key)
    lower_bound = bound is not None
    text = key[bound.end():].strip() if bound else key
    quantity = number_parser(text)
    if quantity is not None and (quantity < 0 or lower_bound and quantity == 0):
        quantity = None
    return observation(raw, location_type, version, quantity=quantity, lower_bound=lower_bound)
