"""CLI: calculate current retail prices from eligible supplier offers."""
import argparse
from db import assert_migrations_current
from pricing import run_pricing

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--currency", help="ISO currency, e.g. RUB")
    parser.add_argument("--master-product-id", type=int, action="append", dest="ids")
    args=parser.parse_args()
    assert_migrations_current()
    print(run_pricing(master_product_ids=args.ids,currency=args.currency))
