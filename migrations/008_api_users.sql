-- ITProvision 0.6.4: пользователи HTTP API.
-- Пароль не хранится: только PBKDF2-хеш с индивидуальной солью.
-- Секреты и учётные данные из этого модуля наружу не выдаются (A-02, A-03).
CREATE TABLE IF NOT EXISTS api_users (
  id BIGSERIAL PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'operator' CHECK (role IN ('admin','operator')),
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_login_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS ix_api_users_role ON api_users(role) WHERE is_active = TRUE;
