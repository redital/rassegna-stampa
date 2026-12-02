#!/bin/bash
# Eseguito da Postgres solo al primo avvio, a volume dati vuoto.
# Crea i due database (Miniflux e servizio rassegna) con utenti separati e abilita pgvector in "rassegna".
set -e

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    CREATE ROLE miniflux LOGIN PASSWORD '${MINIFLUX_DB_PASSWORD}';
    CREATE DATABASE miniflux OWNER miniflux;
    CREATE ROLE rassegna LOGIN PASSWORD '${RASSEGNA_DB_PASSWORD}';
    CREATE DATABASE rassegna OWNER rassegna;
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname rassegna <<-EOSQL
    CREATE EXTENSION IF NOT EXISTS vector;
EOSQL
