"""Transactional acceptance in the isolated PostgreSQL CI cluster."""
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from tests.test_import_profiles import HEADER, ROW, csv_profile


class ImportPostgresIntegration(unittest.TestCase):
    def test_worker_mapped_import_quarantine_and_snapshot(self):
        from api import put_import_profile
        from db import connect, jsonb, require_test_target
        from importer import import_supplier
        from worker import _build_file_adapter

        require_test_target()
        supplier = "import_" + uuid4().hex
        city = "Fixture City"
        with TemporaryDirectory() as folder:
            config = {"price_dir": folder, "shipment_city": city}
            full = csv_profile(snapshot=True, expected_count=2)
            partial = csv_profile(version="v2")
            with connect() as conn:
                supplier_id = conn.execute("""INSERT INTO suppliers(code,name,adapter_code,config)
                  VALUES (%s,'Synthetic','file_price',%s) RETURNING id""", (supplier, jsonb(config))).fetchone()["id"]

            def configure(profile):
                with connect() as conn:
                    put_import_profile(supplier_id, profile, {"role": "admin"}, conn)
                config["import_profile"] = profile.model_dump(mode="json")

            def perform(data):
                Path(folder, "sample.csv").write_text(data, encoding="utf-8")
                adapter, selected_city = _build_file_adapter(dict(supplier_code=supplier, supplier_config=config))
                return import_supplier(adapter, selected_city, config=config)

            def state():
                with connect() as conn:
                    rows = conn.execute("""SELECT p.external_id, p.vat_percent, p.units,
                      p.source_payload, o.available_for_order, o.last_seen_at, st.quantity, price.currency,
                      price.amount
                      FROM supplier_products p JOIN supplier_offers o ON o.supplier_product_id=p.id
                      JOIN supplier_offer_stocks st ON st.offer_id=o.id
                      JOIN supplier_offer_prices price ON price.offer_id=o.id AND price.price_type='order'
                      WHERE p.supplier_id=%s ORDER BY p.external_id""", (supplier_id,)).fetchall()
                return {row["external_id"]: row for row in rows}

            b = ROW.replace("A;", "B;", 1)
            c = ROW.replace("A;", "C;", 1)
            configure(full)
            self.assertEqual(perform(HEADER + ROW + b)["offers"], 2)
            original = state()
            self.assertEqual(original["A"]["quantity"], Decimal("2.5"))
            self.assertEqual(perform(HEADER + ROW + b)["offers"], 2)
            self.assertEqual(state(), original)
            self.assertEqual(original["A"]["currency"], "USD")
            self.assertEqual(original["A"]["vat_percent"], Decimal("20"))
            self.assertTrue(original["A"]["source_payload"]["import_v1"][city]["prices"]["order"]["vat_included"])
            for damaged in (HEADER + b, HEADER + b + c.replace("10,13", "-1")):
                with self.assertRaisesRegex(ValueError, "preview_rejected"):
                    perform(damaged)
                self.assertEqual(state(), original)

            configure(partial)
            perform(HEADER + c)
            self.assertEqual(set(state()), {"A", "B", "C"})
            self.assertIsNone(state()["A"]["available_for_order"])

            configure(full.model_copy(update={"version": "v3"}))
            perform(HEADER + b + c)
            self.assertFalse(state()["A"]["available_for_order"])
            self.assertIsNone(state()["B"]["available_for_order"])
            with self.assertRaisesRegex(ValueError, "старше"):
                perform(HEADER + ROW + b)
            self.assertFalse(state()["A"]["available_for_order"])
