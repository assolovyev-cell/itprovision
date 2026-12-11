-- ADR-018: контракт ссылок на секреты — только env: и file:.
-- Ограничение добавляется NOT VALID, чтобы не ломать базы, где уже есть
-- legacy-строки вида vault:... (новые записи и обновления запрещаются сразу).
-- Если таких строк нет, ограничение валидируется в той же миграции.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'supplier_connections_secret_ref_contract'
          AND conrelid = 'supplier_connections'::regclass
    ) THEN
        ALTER TABLE supplier_connections
            ADD CONSTRAINT supplier_connections_secret_ref_contract
            CHECK (secret_ref IS NULL OR secret_ref LIKE 'env:%' OR secret_ref LIKE 'file:%') NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM supplier_connections
        WHERE secret_ref IS NOT NULL
          AND secret_ref NOT LIKE 'env:%'
          AND secret_ref NOT LIKE 'file:%'
    ) THEN
        ALTER TABLE supplier_connections
            VALIDATE CONSTRAINT supplier_connections_secret_ref_contract;
    END IF;
END $$;
