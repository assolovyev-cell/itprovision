"""Детерминированный тестовый поставщик, реализующий тот же SupplierAdapter."""
from decimal import Decimal
from supplier_contract import (CONTRACT_VERSION, SupplierCategory, SupplierContent,
    SupplierOffer, SupplierPrice, SupplierProduct, SupplierStock)

class TestSupplierAdapter:
    supplier_code = "demo"
    contract_version = CONTRACT_VERSION

    def get_categories(self):
        return (
            SupplierCategory("demo", "ROOT", "Тестовый каталог"),
            SupplierCategory("demo", "LAP", "Ноутбуки", "ROOT", ("Тестовый каталог", "Ноутбуки")),
        )

    def get_offers(self, category_ids, shipment_city, **options):
        if "LAP" not in category_ids:
            return ()
        result = []
        for n in range(1, 4):
            pid = f"DEMO-{n:03d}"
            product = SupplierProduct("demo", pid, f"DEMO-MPN-{n}", "DemoBrand",
                f"Тестовый ноутбук {n}", f"Тестовый ноутбук {n}", f"Demo laptop {n}", "LAP",
                vat_percent=Decimal("20"), country_code="CN", units="шт")
            prices = (SupplierPrice("order", Decimal(50000 + n * 1000), "RUB"),
                      SupplierPrice("end_user_web", Decimal(65000 + n * 1000), "RUB"))
            stock = () if n == 3 else (SupplierStock("DEMO-WH", "warehouse", "Тестовый склад",
                Decimal(n * 2), can_reserve=True),)
            result.append(SupplierOffer("demo", pid, shipment_city, product, prices, stock,
                True, Decimal("1"), Decimal("1"), False, Decimal("0")))
        return tuple(result)

    def get_content(self, external_product_ids):
        return tuple(SupplierContent("demo", x) for x in external_product_ids)
