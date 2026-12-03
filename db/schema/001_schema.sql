-- Schema del database "rassegna" (versione 001).
-- Applicato da db/init/20-schema.sh al primo avvio del volume; i comandi sono ripetibili
-- (IF NOT EXISTS), quindi si può rilanciare a mano su un volume esistente (vedi README).

-- Articoli raccolti da Miniflux (una riga per voce)
CREATE TABLE IF NOT EXISTS articles (
    id                 bigserial PRIMARY KEY,
    miniflux_entry_id  bigint      NOT NULL UNIQUE,
    miniflux_feed_id   bigint,
    feed_title         text,
    miniflux_category  text,                         -- categoria del feed al momento della raccolta
    title              text        NOT NULL,
    url                text        NOT NULL,
    excerpt            text,                         -- estratto fornito dal feed (testo originale)
    published_at       timestamptz,
    fetched_at         timestamptz NOT NULL DEFAULT now(),
    blacklisted_by     text,                         -- nome della regola di blacklist; NULL se non esclusa
    duplicate_of       bigint REFERENCES articles(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS articles_published_at_idx ON articles (published_at);
CREATE INDEX IF NOT EXISTS articles_fetched_at_idx   ON articles (fetched_at);
CREATE INDEX IF NOT EXISTS articles_duplicate_of_idx ON articles (duplicate_of);

-- Vettori degli articoli. La colonna è "vector" senza dimensione: si può cambiare modello
-- senza modificare la tabella; il modello usato è indicato accanto al vettore.
CREATE TABLE IF NOT EXISTS embeddings (
    article_id  bigint      NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    model       text        NOT NULL,
    embedding   vector      NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (article_id, model)
);

-- Vettori delle descrizioni degli argomenti (le descrizioni stanno nel YAML).
-- L'hash della descrizione permette di ricalcolare il vettore quando il testo cambia.
CREATE TABLE IF NOT EXISTS topic_profiles (
    topic_key         text        NOT NULL,
    model             text        NOT NULL,
    description_hash  text        NOT NULL,
    embedding         vector      NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (topic_key, model, description_hash)
);

-- Argomenti assegnati a ciascun articolo (anche più di uno)
CREATE TABLE IF NOT EXISTS article_topics (
    article_id   bigint      NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    topic_key    text        NOT NULL,
    similarity   real,                                -- NULL se assegnato in modo deterministico (categoria)
    is_primary   boolean     NOT NULL DEFAULT false,  -- argomento con la maggiore similarità
    assigned_by  text        NOT NULL CHECK (assigned_by IN ('category', 'embedding')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (article_id, topic_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS article_topics_one_primary_idx
    ON article_topics (article_id) WHERE is_primary;

-- Punteggio LLM per articolo e argomento
CREATE TABLE IF NOT EXISTS scores (
    article_id      bigint      NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    topic_key       text        NOT NULL,
    score           smallint    NOT NULL,
    model           text        NOT NULL,
    prompt_version  text        NOT NULL,             -- hash di prompt e rubrica usati
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (article_id, topic_key)
);

-- Una riga per esecuzione della pipeline
CREATE TABLE IF NOT EXISTS runs (
    id           bigserial   PRIMARY KEY,
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text        NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed')),
    config       jsonb,                               -- copia del YAML usato
    warnings     jsonb       NOT NULL DEFAULT '[]'::jsonb,
    error        text
);

-- Esito di ogni articolo in ogni esecuzione: perché è stato scelto o scartato
CREATE TABLE IF NOT EXISTS run_articles (
    run_id        bigint      NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    article_id    bigint      NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    topic_key     text,                               -- argomento prevalente nell'esecuzione
    score         smallint,
    selected      boolean     NOT NULL DEFAULT false,
    drop_reason   text,                               -- es. blacklist, duplicate, no_topic, embedding_cut, below_threshold, topic_max
    rank          integer,                            -- posizione nella rassegna, se selezionato
    delivered_at  timestamptz,
    PRIMARY KEY (run_id, article_id)
);
CREATE INDEX IF NOT EXISTS run_articles_article_idx ON run_articles (article_id);

-- Valutazioni esplicite dell'utente, per argomento. Gli eventi si accumulano; vale l'ultimo.
CREATE TABLE IF NOT EXISTS feedback (
    id          bigserial   PRIMARY KEY,
    article_id  bigint      NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    topic_key   text        NOT NULL,
    run_id      bigint      REFERENCES runs(id) ON DELETE SET NULL,
    label       smallint    NOT NULL CHECK (label IN (-1, 1)),
    channel     text,                                 -- es. telegram, ntfy
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS feedback_article_topic_idx ON feedback (article_id, topic_key, created_at DESC);

CREATE OR REPLACE VIEW feedback_latest AS
    SELECT DISTINCT ON (article_id, topic_key) *
    FROM feedback
    ORDER BY article_id, topic_key, created_at DESC, id DESC;
