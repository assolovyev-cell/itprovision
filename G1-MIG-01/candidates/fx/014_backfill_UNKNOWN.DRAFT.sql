-- DRAFT ONLY. Run inventory first; do not apply without approval. Stop legacy writers or use approved CAS protocol.
BEGIN;
INSERT INTO fx.fx_offer_price_current(offer_id,price_type,legacy_price_id,procurement_snapshot_id,generation,state)
SELECT offer_id,price_type,id,NULL,0,'UNKNOWN' FROM public.supplier_offer_prices
ON CONFLICT(offer_id,price_type) DO NOTHING;
SELECT state,count(*) FROM fx.fx_offer_price_current GROUP BY state ORDER BY state;
-- Dry-run default: no persistent change. Replace only in separately approved execution plan.
ROLLBACK;
