"""Ручной запуск сопоставления после импорта поставщиков."""
from db import assert_migrations_current
from matching import run_matching

if __name__ == "__main__":
    assert_migrations_current()
    print("Результат сопоставления:", run_matching())
