ARG PG_TAG=pg17
FROM pgvector/pgvector:${PG_TAG}
COPY init/ /docker-entrypoint-initdb.d/
COPY schema/ /opt/rassegna/schema/
RUN chmod +x /docker-entrypoint-initdb.d/*.sh
