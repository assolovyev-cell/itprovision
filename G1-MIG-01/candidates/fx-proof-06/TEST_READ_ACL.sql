GRANT USAGE ON SCHEMA public,fx TO fx_initial_service,fx_initial_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA fx TO fx_initial_service,fx_initial_reader;
GRANT SELECT ON public.publishER_settings,public.master_products,public.master_categories,
 public.master_product_categories,public.supplier_category_mappings,public.supplier_product_content,
 public.supplier_products,public.suppliers,public.supplier_categories,public.supplier_offers,
 public.supplier_offer_prices,public.supplier_offer_stocks,public.product_match_decisions,
 public.finance_tax_profiles,public.schema_migrations,public.pricing_rules,public.pricing_calculations,
 public.master_product_prices,public.currency_rates TO fx_initial_service,fx_initial_reader;
GRANT EXECUTE ON FUNCTION fx.initial_control_digest(bigint) TO fx_initial_service,fx_initial_reader;
GRANT USAGE ON SCHEMA public TO fx_initial_audit;
GRANT INSERT ON public.connector_requests TO fx_initial_audit;
GRANT USAGE ON SEQUENCE public.connector_requests_id_seq TO fx_initial_audit;
