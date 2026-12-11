-- Candidate only. Not part of the production Migration Gate 001–010 batch.
CREATE TABLE public.finance_tax_profiles (
  scope_key text NOT NULL,
  version text NOT NULL,
  valid_from timestamptz NOT NULL,
  valid_until timestamptz,
  treatment jsonb NOT NULL CHECK (jsonb_typeof(treatment) = 'object'),
  created_at timestamptz NOT NULL DEFAULT now(),
  created_by text NOT NULL,
  PRIMARY KEY (scope_key, version),
  UNIQUE (scope_key, valid_from),
  CHECK (scope_key ~ '^(company|supplier:[1-9][0-9]*)$'),
  CHECK (valid_until IS NULL OR valid_until > valid_from)
);
REVOKE ALL ON public.finance_tax_profiles FROM PUBLIC;
