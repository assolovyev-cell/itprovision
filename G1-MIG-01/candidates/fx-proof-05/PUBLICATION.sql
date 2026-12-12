-- Только изолированный кандидат. Не инициализирует policy/risk state.
CREATE TABLE fx.fx_publication_candidate (
    id integer PRIMARY KEY CHECK (id=1)
);
INSERT INTO fx.fx_publication_candidate VALUES (1);
REVOKE ALL ON fx.fx_publication_candidate FROM PUBLIC;
