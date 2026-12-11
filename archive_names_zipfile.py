#!/usr/bin/env python3
"""Сборка релизного архива с UTF-8-именами (ADR-016).

Использование:
    python archive_names_zipfile.py <исходный_каталог> <выходной_zip>

Модуль zipfile выставляет флаг 0x800 (имя записано в UTF-8) автоматически для
не-ASCII имён, поэтому архив читается одинаково в Windows, Linux и в Проводнике.
После сборки скрипт проверяет флаги и печатает отчёт.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path


def build(source: Path, target: Path) -> int:
    if not source.is_dir():
        print(f"Каталог не найден: {source}")
        return 2
    base = source.parent
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            if path.is_dir():
                continue
            if any(part in {".git", "__pycache__", ".pytest_cache"} for part in path.parts):
                continue
            archive.write(path, path.relative_to(base).as_posix())
    return 0


def verify(target: Path) -> int:
    problems: list[str] = []
    with zipfile.ZipFile(target) as archive:
        for info in archive.infolist():
            if any(ord(ch) > 127 for ch in info.filename) and not info.flag_bits & 0x800:
                problems.append(f"нет UTF-8-флага: {info.filename}")
    if problems:
        print("ПРОБЛЕМЫ:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"OK: {target.name} — все имена записей с UTF-8-флагом")
    return 0


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    source = Path(sys.argv[1]).resolve()
    target = Path(sys.argv[2]).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    code = build(source, target)
    if code:
        return code
    return verify(target)


if __name__ == "__main__":
    raise SystemExit(main())
