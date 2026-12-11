# G1-DB-01C — Compatibility map: tax metrics to existing ITProvision data

Status: STATIC ARCHITECTURE REVIEW
Reviewed base: 353545d3475016841128ba2b66045d376830febe
Implementation branch: feature/mvp-tax-profitability-metrics
Validation: GitHub Actions run 48739959626 SUCCESS for pricing + tax unit tests.
No DDL or database operation performed.

## 1. Confirmed current fields

### Supplier adapter contract
- SupplierProduct.vat_percent is Optional[Decimal].
- OCS adapter maps product.vatPercent into SupplierProduct.vat_percent.
- This is a product-level percentage from the supplier payload.
- The current contract does not state whether it represents supplier tax regime, input VAT charged, input VAT recoverability, or the VAT treatment of the procurement amount.

### PostgreSQL
- migrations/001_initial_schema.sql stores supplier_products.vat_percent as NUMERIC(8,3).
- supplier_offer_prices stores amount NUMERIC(20,6), currency CHAR(3), price_type and observed_at.
- The schema has no explicit fields for:
  - supplier tax regime / VAT registration status;
  - whether a specific procurement price includes VAT;
  - whether input VAT is recoverable;
  - evidence/source of the VAT treatment;
  - retail output VAT profile or whether the retail price includes VAT;
  - effective-dated organisation tax profile.
- supplier_products.vat_percent alone is insufficient to derive these facts.

### Pricing and Publisher
- Pricing Engine currently calculates commercial retail price using the existing procurement price, markup, minimum margin, RRP constraints and commercial rounding grid.
- Publisher currently exposes its existing product fields including price, currency, status and stock. It must not be changed by this task.
- No tax metrics are currently persisted in pricing_calculations or exposed by the public Creatium serializer.

## 2. Safety conclusion

Do not infer recoverable input VAT from supplier_products.vat_percent.
Do not treat VAT percentage on an OCS product as proof that the supplier charged VAT on the selected procurement price.
Do not subtract input VAT unless price inclusion, rate and recoverability are independently known.
Do not add VAT to the current retail price or alter commercial pricing as a side effect of this management reporting feature.

The pure calculator in tax_calculator.py is safe as an isolated computation boundary because it requires explicit procurement VAT inclusion and recovery inputs. Integration must map those inputs from verified records; until then the UI should show "Недостаточно налоговых данных" and not fabricate after-tax profitability.

## 3. Recommended next internal contract (no migration yet)

A versioned internal TaxContext should carry:
- profile_id / profile_version;
- jurisdiction = RU;
- tax_regime = OSNO;
- output_vat_rate and profit_tax_rate;
- effective_from / effective_until;
- sale_price_vat_included;
- procurement_price_vat_included;
- procurement_input_vat_rate;
- input_vat_recoverability = recoverable | non_recoverable | unknown;
- evidence_source and evidence_observed_at;
- direct_costs_known and direct_costs_amount.

Every input must be traceable to a supplier record, administrator-approved supplier tax profile, or explicit product/sale configuration. Unknown remains unknown; no silent defaults to recoverable.

## 4. Recommended staged integration

1. Keep the calculator pure and independent of persistence.
2. Add internal TaxContext validation and mapping tests.
3. Build an admin-only preview/read model that displays commercial margin and estimated net profit separately.
4. Keep public Creatium products/categories/product_properties payload unchanged.
5. Only after schema and retention review, prepare a migration proposal with explicit owner approval.
6. Keep tax reporting separate from price selection and Publisher eligibility. Missing tax metadata may suppress the profitability estimate, but must not silently change existing commercial price calculation or publication eligibility.

## 5. Acceptance tests for the next implementation stage

- OCS vatPercent is retained as source product metadata and is not interpreted as recoverability.
- Supplier with no VAT evidence produces incomplete tax context.
- Explicit non-recoverable input VAT remains in procurement cost.
- Explicit recoverable input VAT is removed only using a known matching rate.
- Price with VAT excluded does not have VAT subtracted again.
- Retail price with/without VAT is controlled by an explicit sales tax profile.
- Changing tax profile effective date does not rewrite historical calculations.
- Pricing selection, ranking, commercial rounding and RRP protection remain unchanged.
- Public Creatium response schema and values remain unchanged.
- No schema migration is required for the pure calculator or initial internal preview.

## 6. CI evidence

Workflow: MVP financial regression
Run ID: 48739959626
Commit: 514316520c70e7def609cda2092116dcdda07e69
Conclusion: SUCCESS
Executed: tests.test_pricing and tests.test_tax_calculator on Python 3.12.

This is unit-level evidence only. PostgreSQL integration, supplier fixture integration, UI and Publisher regression were not run.
