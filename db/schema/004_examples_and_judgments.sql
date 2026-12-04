-- Schema 004: esempi etichettati per il classificatore k-NN, cache dei giudizi dell'LLM
-- e nuovi valori di article_topics.assigned_by.

-- Esempi etichettati con un sotto-topic. Il vettore è una copia (o calcolato dal testo),
-- quindi l'esempio resta valido anche se l'articolo viene cancellato da Miniflux o dal database.
CREATE TABLE IF NOT EXISTS examples (
    id          bigserial   PRIMARY KEY,
    subtopic    text        NOT NULL,
    source      text        NOT NULL DEFAULT 'manual',   -- manual | cluster | ...
    article_id  bigint      REFERENCES articles(id) ON DELETE SET NULL,
    text        text,
    text_hash   text,
    model       text        NOT NULL,
    embedding   vector      NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS examples_article_uidx
    ON examples (model, subtopic, article_id) WHERE article_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS examples_text_uidx
    ON examples (model, subtopic, text_hash) WHERE text_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS examples_model_idx ON examples (model);

-- Cache dei giudizi dell'LLM sui casi dubbi: stessa notizia, stessi candidati, stesso prompt
-- e stesso modello non richiamano il modello una seconda volta.
CREATE TABLE IF NOT EXISTS llm_judgments (
    article_id  bigint      NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    cache_key   text        NOT NULL,
    model       text        NOT NULL,
    candidates  jsonb       NOT NULL,
    chosen      jsonb       NOT NULL,
    seconds     real,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (article_id, cache_key)
);

ALTER TABLE article_topics DROP CONSTRAINT IF EXISTS article_topics_assigned_by_check;
ALTER TABLE article_topics ADD CONSTRAINT article_topics_assigned_by_check
    CHECK (assigned_by IN ('category', 'embedding', 'knn', 'knn_llm'));
