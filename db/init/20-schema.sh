#!/bin/bash
# Applica lo schema al database "rassegna" (primo avvio a volume vuoto).
# Gli oggetti vengono creati dall'utente "rassegna" tramite il socket locale del container.
set -e

for f in /opt/rassegna/schema/*.sql; do
    echo "Applico lo schema: $f"
    psql -v ON_ERROR_STOP=1 --username rassegna --dbname rassegna -f "$f"
done
