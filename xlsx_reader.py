"""Чтение прайс-файлов Excel: .xlsx (openpyxl) и .xls (xlrd), без pandas.

Модуль возвращает строки как строки: разбор чисел, дат и денег — задача
`normalizer.py`, чтобы правила нормализации были в одном месте.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def read_rows(path, *, sheet: Optional[str] = None) -> list:
    """Все строки листа как списки строк; пустые хвостовые колонки убраны."""
    target = Path(path)
    suffix = target.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        return _read_xlsx(target, sheet)
    if suffix == ".xls":
        return _read_xls(target, sheet)
    raise ValueError(f"Неподдерживаемый формат прайс-файла: {target.suffix}")


def _read_xlsx(path: Path, sheet: Optional[str]):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError("Для чтения .xlsx нужен openpyxl: pip install openpyxl") from exc
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        worksheet = workbook[sheet] if sheet else workbook.worksheets[0]
        rows = []
        for raw in worksheet.iter_rows(values_only=True):
            cells = [_cell_text(value) for value in raw]
            while cells and cells[-1] == "":
                cells.pop()
            rows.append(cells)
        return rows
    finally:
        workbook.close()


def _read_xls(path: Path, sheet: Optional[str]):
    try:
        import xlrd
    except ImportError as exc:
        raise RuntimeError("Для чтения .xls нужен xlrd: pip install xlrd") from exc
    book = xlrd.open_workbook(str(path))
    worksheet = book.sheet_by_name(sheet) if sheet else book.sheet_by_index(0)
    rows = []
    for row_index in range(worksheet.nrows):
        cells = [_cell_text(worksheet.cell_value(row_index, col)) for col in range(worksheet.ncols)]
        while cells and cells[-1] == "":
            cells.pop()
        rows.append(cells)
    return rows


def read_table(path, *, sheet: Optional[str] = None, header_row: int = 0,
               data_start: Optional[int] = None) -> tuple:
    """Таблица как (заголовок, строки данных с номерами строк файла).

    header_row — индекс строки с заголовками (с нуля), data_start — индекс первой
    строки данных (по умолчанию следующая за заголовком).
    """
    rows = read_rows(path, sheet=sheet)
    if not rows:
        return [], []
    header = rows[header_row] if header_row < len(rows) else []
    first = data_start if data_start is not None else header_row + 1
    data = []
    for index in range(first, len(rows)):
        cells = rows[index]
        if not any(cell.strip() for cell in cells):
            continue
        data.append((index + 1, cells))
    return header, data