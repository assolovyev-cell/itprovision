"""Ручной запуск синхронизации OCS через общий ITProvision pipeline."""
import os
from db import assert_migrations_current
from importer import import_supplier
from ocs_client import OcsClient
from ocs_adapter import OcsAdapter

def main():
    assert_migrations_current()
    client = OcsClient(
        os.environ["OCS_API_KEY"], os.getenv("OCS_BASE_URL", "https://connector.b2b.ocs.ru"),
        max_per_hour=int(os.getenv("OCS_RATE_LIMIT_PER_HOUR", "200")),
        state_file="/tmp/itprovision-ocs-rate.json",
        retries=int(os.getenv("OCS_RETRIES", "4")),
        retry_base_seconds=float(os.getenv("OCS_RETRY_BASE_SECONDS", "30")))
    result = import_supplier(OcsAdapter(client), os.getenv("OCS_SHIPMENT_CITY", "Москва"),
        environment=os.getenv("ITPROVISION_ENVIRONMENT", "test"),
        config={"contract_version": "1.0", "freshness_policy": {"price_stale_hours": 18, "stock_stale_hours": 12}})
    print("Импорт завершён:", result)

if __name__ == "__main__": main()
