"""Bounded file decoding for declarative import profiles."""
import csv
from io import BytesIO, StringIO
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from import_profile import MAX_BYTES, MAX_ROWS, XML_PATH
from xlsx_reader import _cell_text

MAX_COLUMNS = 128
MAX_CELL = 16_384


class InputError(ValueError):
    def __init__(self, reason, row=None, column=None):
        super().__init__(reason)
        self.row = row
        self.column = column


class BoundedXml(ET.TreeBuilder):
    depth = 0
    nodes = 0

    def doctype(self, name, pubid, system):
        raise InputError("xml_dtd_forbidden")

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        if self.depth > 32 or self.nodes > 300_000 or len(attrs) > MAX_COLUMNS:
            raise InputError("xml_limit")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def xml_value(node, selector):
    if not XML_PATH.fullmatch(selector):
        raise InputError("xml_selector")
    prefix, _, field = selector.rpartition("/")
    if field.startswith("@") or field == "#text":
        if prefix:
            targets = node.findall(prefix)
            if len(targets) > 1:
                raise InputError("xml_ambiguous_field")
            node = targets[0] if targets else None
        if node is None:
            return None
        return node.text if field == "#text" else node.get(field[1:])
    targets = node.findall(selector)
    if len(targets) > 1:
        raise InputError("xml_ambiguous_field")
    return targets[0].text if targets else None


class TypedRow(dict):
    """Опциональный снимок типов прочитанных ячеек; обычный mapping не меняется."""

    def __init__(self, values, kinds, columns):
        super().__init__(values)
        self.cell_kinds = kinds
        self.column_numbers = columns


def table_rows(raw, profile, *, include_cell_types=False):
    if profile.format == "csv":
        reader = csv.reader(StringIO(raw.decode(profile.encoding), newline=""), delimiter=profile.delimiter,
                            quotechar=profile.quotechar, strict=True)
        try:
            while True:
                line = reader.line_num + 1
                row = next(reader, None)
                if row is None:
                    break
                if include_cell_types:
                    yield line, row, ["CSV_TEXT"] * len(row)
                else:
                    yield line, row
        except csv.Error as exc:
            raise InputError("csv_malformed", reader.line_num) from exc
    elif profile.format == "xlsx":
        from openpyxl import load_workbook
        with ZipFile(BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) > 512 or sum(member.file_size for member in members) > 96 * 1024 * 1024:
                raise InputError("xlsx_archive_limit")
        book = load_workbook(BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        try:
            sheet = book[profile.sheet] if profile.sheet else book.worksheets[0]
            if ((sheet.max_row or 0) > MAX_ROWS + 100 or (sheet.max_column or 0) > MAX_COLUMNS):
                raise InputError("sheet_limit")
            if include_cell_types:
                for number, cells in enumerate(sheet.iter_rows(values_only=False), 1):
                    values = [cell.value for cell in cells]
                    kinds = [
                        "MISSING" if cell.value is None else
                        "WORKBOOK_TEXT_READBACK" if cell.data_type in ("s", "str", "inlineStr") else
                        "WORKBOOK_NUMERIC_READBACK" if cell.data_type == "n" else
                        "WORKBOOK_OTHER_READBACK"
                        for cell in cells
                    ]
                    yield number, [_cell_text(value) for value in values], kinds
            else:
                for number, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    yield number, [_cell_text(value) for value in row]
        finally:
            book.close()
    else:
        import xlrd
        book = xlrd.open_workbook(file_contents=raw, on_demand=True)
        try:
            sheet = book.sheet_by_name(profile.sheet) if profile.sheet else book.sheet_by_index(0)
            if sheet.nrows > MAX_ROWS + 100 or sheet.ncols > MAX_COLUMNS:
                raise InputError("sheet_limit")
            for index in range(sheet.nrows):
                values = [_cell_text(value) for value in sheet.row_values(index)]
                if include_cell_types:
                    kinds = [
                        "MISSING" if kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) else
                        "WORKBOOK_TEXT_READBACK" if kind == xlrd.XL_CELL_TEXT else
                        "WORKBOOK_NUMERIC_READBACK" if kind == xlrd.XL_CELL_NUMBER else
                        "WORKBOOK_OTHER_READBACK"
                        for kind in sheet.row_types(index)
                    ]
                    yield index + 1, values, kinds
                else:
                    yield index + 1, values
        finally:
            book.release_resources()


def read_source(raw, profile, *, include_cell_types=False):
    if len(raw) > MAX_BYTES:
        raise InputError("file_size_limit")
    if profile.format in {"xml", "yml"}:
        try:
            root = ET.fromstring(raw, parser=ET.XMLParser(target=BoundedXml()))
        except ET.ParseError as exc:
            raise InputError("xml_malformed", *exc.position) from exc
        if root.tag != profile.root_tag:
            raise InputError("xml_root_mismatch")
        rows = root.findall(profile.rows)
        if len(rows) > MAX_ROWS:
            raise InputError("row_limit")
        return root, ((index, row, None) for index, row in enumerate(rows, 1))

    mappings = [*profile.fields.values(), *profile.properties.values()]
    mappings += [source for price in profile.prices.values()
                 for source in (price.amount, price.currency, price.rate, price.vat_included) if source]
    mappings += [source for stock in profile.stocks for source in (stock.location, stock.value)]
    mandatory = {mapping.field for mapping in mappings if mapping.field}
    positions = {mapping.column for mapping in mappings if mapping.column}

    def records():
        header = None
        count = 0
        start = profile.data_start or profile.header_row + 1
        is_csv = profile.format == "csv"
        for record in table_rows(raw, profile, include_cell_types=include_cell_types):
            number, cells = record[:2]
            if number > MAX_ROWS * 4 or len(cells) > MAX_COLUMNS or any(len(cell) > MAX_CELL for cell in cells):
                raise InputError("table_limit", number)
            if number == profile.header_row:
                header = [cell.strip() for cell in cells]
                if not header or any(header.count(name) != 1 for name in mandatory if name in header):
                    raise InputError("invalid_header", number)
                if not mandatory.issubset(header) or any(column > len(header) for column in positions):
                    raise InputError("mandatory_column_missing", number)
            elif number >= start and any(cells):
                if header is None:
                    raise InputError("header_missing", profile.header_row)
                count += 1
                if count > MAX_ROWS:
                    raise InputError("row_limit", number)
                if is_csv and len(cells) != len(header) or len(cells) > len(header):
                    yield number, None, repr(cells)[:500]
                else:
                    mapped = dict(zip(header, cells))
                    mapped.update(enumerate(cells, start=1))
                    if include_cell_types:
                        kinds = record[2]
                        typed = dict(zip(header, kinds))
                        typed.update(enumerate(kinds, start=1))
                        columns = {name: index for index, name in enumerate(header, 1)}
                        columns.update((index, index) for index in range(1, len(header) + 1))
                        mapped = TypedRow(mapped, typed, columns)
                    yield number, mapped, None
        if header is None:
            raise InputError("header_missing", profile.header_row)
    return None, records()
