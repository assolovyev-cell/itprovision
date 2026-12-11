#!/usr/bin/env python3
"""Проверка кодировок репозитория по ADR-016.

Запуск:  python tools_check_encoding.py [путь_к_репозиторию]

Проверяет:
  * все текстовые файлы читаются как UTF-8;
  * в файлах нет BOM;
  * имена файлов корректны в UTF-8 (нет следов cp1251/CP437);
  * ZIP-архивы хранят имена с UTF-8-флагом (бит 0x800).

Код возврата: 0 - нарушений нет, 1 - нарушения найдены.
"""
from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent
TEXT_SUFFIXES = {".py", ".sql", ".md", ".txt", ".yaml", ".yml", ".ps1", ".bat", ".cmd", ".json", ".env", ".cfg", ".ini"}
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "data", "export", "node_modules", ".venv"}
MARKERS = ("╨", "Γ", "├", "┐", "└", "Ä", "Ð", "Ñ")


def iter_files() -> list[Path]:
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            yield Path(base) / name


def check_text_files() -> list[str]:
    problems: list[str] = []
    for path in iter_files():
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        raw = path.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            problems.append(f"BOM: {path.relative_to(ROOT)}")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            problems.append(f"не UTF-8: {path.relative_to(ROOT)} ({exc.reason})")
    return problems


def check_names() -> list[str]:
    problems: list[str] = []
    for path in iter_files():
        name = path.name
        if any(marker in name for marker in MARKERS):
            problems.append(f"имя файла повреждено кодировкой: {path.relative_to(ROOT)}")
    return problems


def check_archives() -> list[str]:
    problems: list[str] = []
    for path in iter_files():
        if path.suffix.lower() != ".zip":
            continue
        try:
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    if not info.flag_bits & 0x800 and any(ord(ch) > 127 for ch in info.filename):
                        problems.append(
                            f"архив без UTF-8-флага для имен: {path.relative_to(ROOT)} -> {info.filename}"
                        )
        except zipfile.BadZipFile as exc:
            problems.append(f"повреждённый архив: {path.relative_to(ROOT)} ({exc})")
    return problems


def main() -> int:
    problems = check_text_files() + check_names() + check_archives()
    if not problems:
        print("OK: кодировки соответствуют ADR-016 (UTF-8 без BOM, имена и ZIP-флаги корректны)")
        return 0
    print("НАРУШЕНИЯ ADR-016:")
    for problem in problems:
        print(f"  - {problem}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
