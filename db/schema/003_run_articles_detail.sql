-- Schema 003: dettaglio per esecuzione e articolo (argomenti con similarità, punteggi, ecc.),
-- così ogni report resta fedele anche se gli articoli vengono rielaborati in esecuzioni successive.

ALTER TABLE run_articles ADD COLUMN IF NOT EXISTS detail jsonb NOT NULL DEFAULT '{}'::jsonb;
