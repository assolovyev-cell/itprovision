"""Создание пользователя HTTP API (0.6.4).

Пароль вводится без отображения или берётся из переменной окружения
API_USER_PASSWORD. Значение по умолчанию отсутствует намеренно: пустой
пароль или пароль из репозитория — ошибка конфигурации.

Использование:
    python create_api_user.py admin --role admin
    python create_api_user.py operator --role operator
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from api_core import ApiError
import api_service


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Создание пользователя HTTP API")
    parser.add_argument("username", help="логин пользователя")
    parser.add_argument("--role", default="admin", choices=["admin", "operator"],
                        help="роль: admin — управление, operator — просмотр и запуск заданий")
    parser.add_argument("--password", default=None,
                        help="пароль; если не задан — ввод без отображения или API_USER_PASSWORD")
    args = parser.parse_args(argv)

    password = args.password or os.environ.get("API_USER_PASSWORD")
    if not password:
        if not sys.stdin.isatty():
            print("Пароль не задан: передайте --password или API_USER_PASSWORD", file=sys.stderr)
            return 2
        password = getpass.getpass("Пароль: ")
    try:
        from db import connect
        with connect() as conn:
            user = api_service.create_user(conn, username=args.username,
                                           password=password, role=args.role)
    except ApiError as exc:
        print(f"Ошибка: {exc.message}", file=sys.stderr)
        return 1
    print(f"Пользователь {user['username']} создан, роль {user['role']}, id={user['id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
