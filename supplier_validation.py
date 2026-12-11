"""Pure validation helpers shared by supplier registry and unit tests."""
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_CODE_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")

def validate_supplier_code(code: str) -> str:
    value = str(code or "").strip().lower()
    if not _CODE_RE.fullmatch(value):
        raise ValueError("Код поставщика: 2–64 символа, латиница, цифры, '_' или '-' и начинается с буквы")
    return value

# Контракт ссылок на секреты (ADR-018): только env: и file:.
# vault: исключён — коннектор secret-manager не разворачивается.
ALLOWED_SECRET_REF_PREFIXES = ("env:", "file:")


def validate_secret_ref(secret_ref: str | None, auth_type: str = "none") -> str | None:
    """Проверить ссылку на секрет и вернуть её без изменений.

    Открытые значения запрещены: при auth_type != "none" требуется ссылка
    с префиксом env: или file: и непустым хвостом.
    """
    value = str(secret_ref or "").strip()
    if not value:
        if auth_type == "none":
            return None
        raise ValueError("Для выбранной авторизации требуется secret_ref, а не открытый секрет")
    if not value.startswith(ALLOWED_SECRET_REF_PREFIXES):
        raise ValueError(
            "secret_ref должен ссылаться на env: или file: "
            "(vault: исключён из контракта, ADR-018), открытые секреты запрещены"
        )
    prefix = "env:" if value.startswith("env:") else "file:"
    if not value[len(prefix):].strip():
        raise ValueError("secret_ref должен содержать имя переменной или путь к файлу после " + prefix)
    return value


def validate_timezone(timezone: str) -> str:
    value = str(timezone or "UTC").strip()
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Неизвестный часовой пояс: {value}") from exc
    return value
