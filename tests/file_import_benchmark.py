"""MVP-PERF-01: воспроизводимые синтетические измерения, без БД и сети.

python -m tests.file_import_benchmark --repeats 3
Время измеряется отдельно от tracemalloc. Генерация исключена из замеров.
"""
import argparse
from dataclasses import dataclass
import gc
import importlib.metadata
import json
import os
import platform
from statistics import median
import struct
from time import perf_counter
import tracemalloc
from xml.etree.ElementTree import Element, SubElement, tostring

from adapters.mapped_price import preview
from file_raw_observation import extract_raw_observations
from import_file_reader import read_source
from tests.test_file_import_extended import HEADER, csv_bytes, profile, row, xlsx_bytes


@dataclass(frozen=True)
class Scenario:
    name: str
    format: str
    rows: int
    high_precision: bool = False


SCENARIOS = (
    Scenario("PERF01", "csv", 100),
    Scenario("PERF02", "csv", 1000),
    Scenario("PERF03", "csv", 5000),
    Scenario("PERF04", "csv", 10000),
    Scenario("PERF05", "csv", 30000),
    Scenario("PERF06", "xls", 1000),
    Scenario("PERF07", "xlsx", 10000),
    Scenario("PERF08", "xml", 10000),
    Scenario("PERF09", "yml", 10000),
    Scenario("PERF10", "csv", 10000, True),
)


def environment():
    return {"python": platform.python_version(), "system": platform.system(),
            "release": platform.release(), "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "openpyxl": importlib.metadata.version("openpyxl"),
            "xlrd": importlib.metadata.version("xlrd")}


def fixture_rows(case):
    for index in range(case.rows):
        scale = (12, 13, 21, 60)[index % 4]
        amount = ("100.125" + "0" * (scale-4) + "1" if case.high_precision
                  else f"{100+index % 10000}.12")
        yield row(sku=f"P{index:08d}", name=f"Fixture item {index}",
                  mpn=f"MPN-{index}", gtin="", category=f"IT/Group{index % 20}/Rack",
                  unit="", buy=amount, currency="USD", rate="92.123450000000000000001",
                  warehouse=str(index % 100), reserve="1", transit="2")


def _xls(rows):
    def record(code, value=b""):
        return struct.pack("<HH", code, len(value)) + value

    from itertools import chain
    result = [record(0x0009, struct.pack("<HH", 0x0002, 0x0010))]
    for i, cells in enumerate(chain((HEADER,), rows)):
        for j, value in enumerate(cells):
            if value:
                encoded = value.encode("ascii")
                result.append(record(0x0004, struct.pack("<HH", i, j) + b"\0\0\0"
                                     + bytes([len(encoded)]) + encoded))
    result.append(record(0x000A))
    return b"".join(result)


def make_fixture(case):
    rows = fixture_rows(case)
    if case.format == "csv":
        raw = csv_bytes(rows)
    elif case.format == "xlsx":
        raw = xlsx_bytes(rows)
    elif case.format == "xls":
        raw = _xls(rows)
    elif case.format in ("xml", "yml"):
        root = Element("erp" if case.format == "xml" else "yml_catalog")
        items = SubElement(root, "items")
        for values in rows:
            item = SubElement(items, "item")
            for key, value in zip(HEADER, values):
                SubElement(item, key).text = value
        raw = tostring(root, encoding="utf-8", xml_declaration=True)
    else:
        raise ValueError("unsupported_benchmark_format")
    return raw, profile(case.format, expected_count=case.rows)


def _read(raw, spec):
    _, records = read_source(raw, spec)
    rows = invalid = 0
    for _, _, malformed in records:
        rows += 1
        invalid += malformed is not None
    return {"rows": rows, "malformed": invalid}


def _preview(raw, spec):
    result = preview(raw, spec, "fixture", "Москва")
    return {"rows": result.rows, "offers": len(result.offers),
            "issues": result.issue_count, "reported_issues": len(result.issues)}


def _raw(raw, spec):
    result = extract_raw_observations(raw, spec, supplier="fixture", city="Москва")
    return {"rows": result.rows, "observations": len(result.observations),
            "issues": len(result.issues), "duplicates": len(result.duplicate_ids),
            "domain_valid": sum(item.amount_domain_valid for item in result.observations),
            "legacy_incompatible": sum(not item.legacy_amount_compatible for item in result.observations),
            "exact_text": sum(item.amount is not None and
                              format(item.amount, "f") == item.amount_field.raw
                              for item in result.observations)}


PHASES = {"read": _read, "mapped_preview": _preview, "raw_observations": _raw}


def _check(case, phase, result):
    if result["rows"] != case.rows:
        raise AssertionError((case.name, phase, "row_count", result))
    if phase == "read":
        expected = {"malformed": 0}
    elif phase == "mapped_preview":
        expected = {"offers": 0 if case.high_precision else case.rows,
                    # Дополнительная no_valid_offers при отклонении всех строк.
                    "issues": case.rows + 1 if case.high_precision else 0}
    else:
        expected = {"observations": case.rows, "issues": 0, "duplicates": 0,
                    "domain_valid": case.rows, "exact_text": case.rows,
                    "legacy_incompatible": case.rows if case.high_precision else 0}
    for key, value in expected.items():
        if result.get(key) != value:
            raise AssertionError((case.name, phase, key, value, result))


def measure(case, phase, raw, spec, repeats):
    operation = PHASES[phase]
    durations = []
    baseline = None
    for _ in range(repeats):
        gc.collect()
        started = perf_counter()
        summary = operation(raw, spec)
        elapsed = perf_counter() - started
        _check(case, phase, summary)
        if baseline is not None and baseline != summary:
            raise AssertionError("non_repeatable_summary")
        baseline = summary
        durations.append(elapsed)
    gc.collect()
    tracemalloc.start()
    try:
        summary = operation(raw, spec)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    _check(case, phase, summary)
    if summary != baseline:
        raise AssertionError("memory_pass_summary_mismatch")
    middle = median(durations)
    return {
        "scenario": case.name, "format": case.format, "input_rows": case.rows,
        "input_bytes": len(raw), "phase": phase, "high_precision": case.high_precision,
        "repeats": repeats, "seconds": [round(t, 6) for t in durations],
        "median_seconds": round(middle, 6), "min_seconds": round(min(durations), 6),
        "max_seconds": round(max(durations), 6),
        "rows_per_second": round(case.rows / middle, 2),
        "peak_traced_bytes": peak, "summary": baseline,
    }


def run_scenario(case, repeats=3):
    if type(repeats) is not int or repeats < 1:
        raise ValueError("positive_repeats_required")
    raw, spec = make_fixture(case)
    for phase in PHASES:
        yield measure(case, phase, raw, spec, repeats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--scenario", choices=[case.name for case in SCENARIOS], action="append")
    args = parser.parse_args()
    print("PERF_ENV " + json.dumps(environment(), sort_keys=True), flush=True)
    for case in SCENARIOS:
        if not args.scenario or case.name in args.scenario:
            for result in run_scenario(case, args.repeats):
                print("PERF_RESULT " + json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
