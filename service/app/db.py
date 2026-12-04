"""Accesso al database."""
import json
import os

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


def connect() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=10)


def _jsonb(value) -> Jsonb:
    return Jsonb(value, dumps=lambda obj: json.dumps(obj, default=str))


def vector_literal(values) -> str:
    return "[" + ",".join(repr(float(x)) for x in values) + "]"


# ---- esecuzioni ----

def create_run(config: dict) -> int:
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO runs (config) VALUES (%s) RETURNING id", (_jsonb(config),)
        ).fetchone()
        return row["id"]


def finish_run(run_id: int, status: str, stats: dict, warnings: list, error: str | None) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE runs SET finished_at = now(), status = %s, stats = %s, warnings = %s, error = %s"
            " WHERE id = %s",
            (status, _jsonb(stats), _jsonb(warnings), error, run_id),
        )


def update_run_progress(run_id: int, stats: dict, warnings: list) -> None:
    """Salva le statistiche parziali mentre l'esecuzione è in corso."""
    with connect() as conn:
        conn.execute(
            "UPDATE runs SET stats = %s, warnings = %s WHERE id = %s",
            (_jsonb(stats), _jsonb(warnings), run_id),
        )


def get_run(run_id: int) -> dict | None:
    with connect() as conn:
        return conn.execute(
            "SELECT id, started_at, finished_at, status, stats, warnings, error FROM runs WHERE id = %s",
            (run_id,),
        ).fetchone()


def list_runs(limit: int = 10) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            "SELECT id, started_at, finished_at, status, error FROM runs ORDER BY id DESC LIMIT %s",
            (limit,),
        ).fetchall()


def fail_stale_runs() -> int:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE runs SET status = 'failed', finished_at = now(),"
            " error = 'interrotta (riavvio del servizio)' WHERE status = 'running'"
        )
        return cur.rowcount


def save_run_articles(run_id: int, rows: list[tuple]) -> None:
    """rows: (article_id, drop_reason, topic_key, detail_dict)."""
    with connect() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO run_articles (run_id, article_id, drop_reason, topic_key, detail)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [(run_id, a, r, t, _jsonb(d)) for a, r, t, d in rows],
            )


def get_run_full(run_id: int) -> dict | None:
    with connect() as conn:
        return conn.execute(
            "SELECT id, started_at, finished_at, status, config, stats, warnings, error"
            " FROM runs WHERE id = %s",
            (run_id,),
        ).fetchone()


def run_articles_report(run_id: int) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            "SELECT ra.article_id, ra.topic_key, ra.selected, ra.drop_reason, ra.rank, ra.detail,"
            " a.miniflux_entry_id, a.feed_title, a.miniflux_category, a.title, a.url, a.excerpt,"
            " a.published_at"
            " FROM run_articles ra JOIN articles a ON a.id = ra.article_id"
            " WHERE ra.run_id = %s ORDER BY ra.article_id",
            (run_id,),
        ).fetchall()


def feedback_latest_for(article_ids: list[int]) -> list[dict]:
    if not article_ids:
        return []
    with connect() as conn:
        return conn.execute(
            "SELECT article_id, topic_key, label, created_at FROM feedback_latest"
            " WHERE article_id = ANY(%s)",
            (article_ids,),
        ).fetchall()


def schema_problems() -> list[str]:
    """Elenca cosa manca nello schema (vuoto = tutto a posto)."""
    with connect() as conn:
        row = conn.execute(
            "SELECT (to_regclass('public.articles') IS NOT NULL) AS articles,"
            " (to_regclass('public.state') IS NOT NULL) AS state,"
            " EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'"
            "         AND table_name = 'runs' AND column_name = 'stats') AS runs_stats,"
            " EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'"
            "         AND table_name = 'run_articles' AND column_name = 'detail') AS detail"
        ).fetchone()
    problems = []
    if not row["articles"]:
        problems.append("lo schema non è stato applicato (001)")
    if not (row["state"] and row["runs_stats"]):
        problems.append("manca la migrazione 002")
    if not row["detail"]:
        problems.append("manca la migrazione 003")
    return problems


# ---- stato ----

def get_state(conn, key: str):
    row = conn.execute("SELECT value FROM state WHERE key = %s", (key,)).fetchone()
    return row["value"] if row else None


def set_state(conn, key: str, value) -> None:
    conn.execute(
        "INSERT INTO state (key, value) VALUES (%s, %s)"
        " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
        (key, _jsonb(value)),
    )


# ---- articoli ----

_ARTICLE_COLUMNS = (
    "a.id, a.miniflux_entry_id AS entry_id, a.title, a.url, a.excerpt,"
    " a.miniflux_category AS category, a.feed_title, a.published_at"
)


def insert_article(conn, article: dict) -> bool:
    row = conn.execute(
        "INSERT INTO articles (miniflux_entry_id, miniflux_feed_id, feed_title, miniflux_category,"
        " title, url, excerpt, published_at)"
        " VALUES (%(entry_id)s, %(feed_id)s, %(feed_title)s, %(category)s, %(title)s, %(url)s,"
        " %(excerpt)s, %(published_at)s)"
        " ON CONFLICT (miniflux_entry_id) DO NOTHING RETURNING id",
        article,
    ).fetchone()
    return row is not None


def pending_articles(conn, max_age_hours: float) -> list[dict]:
    """Articoli raccolti di recente che non fanno ancora parte di un'esecuzione conclusa."""
    return conn.execute(
        f"SELECT {_ARTICLE_COLUMNS} FROM articles a"
        " WHERE a.fetched_at > now() - make_interval(secs => %s)"
        " AND NOT EXISTS (SELECT 1 FROM run_articles ra JOIN runs r ON r.id = ra.run_id"
        "                 WHERE ra.article_id = a.id AND r.status = 'done')"
        " ORDER BY a.published_at NULLS LAST, a.id",
        (max_age_hours * 3600,),
    ).fetchall()


def recent_articles(conn, hours: float) -> list[dict]:
    """Per i test: tutti gli articoli raccolti nelle ultime N ore, anche già elaborati."""
    return conn.execute(
        f"SELECT {_ARTICLE_COLUMNS} FROM articles a"
        " WHERE a.fetched_at > now() - make_interval(secs => %s)"
        " ORDER BY a.published_at NULLS LAST, a.id",
        (hours * 3600,),
    ).fetchall()


def set_blacklisted(conn, pairs: list[tuple]) -> None:
    """pairs: (nome_regola_o_None, article_id)."""
    with conn.cursor() as cur:
        cur.executemany("UPDATE articles SET blacklisted_by = %s WHERE id = %s", pairs)


# ---- embedding ----

def embedded_ids(conn, ids: list[int], model: str) -> set[int]:
    rows = conn.execute(
        "SELECT article_id FROM embeddings WHERE model = %s AND article_id = ANY(%s)",
        (model, ids),
    ).fetchall()
    return {r["article_id"] for r in rows}


def insert_embedding(conn, article_id: int, model: str, vector) -> None:
    conn.execute(
        "INSERT INTO embeddings (article_id, model, embedding) VALUES (%s, %s, %s::vector)"
        " ON CONFLICT DO NOTHING",
        (article_id, model, vector_literal(vector)),
    )


# ---- argomenti ----

def profile_keys(conn, model: str) -> set[str]:
    rows = conn.execute(
        "SELECT topic_key || ':' || description_hash AS k FROM topic_profiles WHERE model = %s",
        (model,),
    ).fetchall()
    return {r["k"] for r in rows}


def insert_profile(conn, topic_key: str, model: str, description_hash: str, vector) -> None:
    conn.execute(
        "INSERT INTO topic_profiles (topic_key, model, description_hash, embedding)"
        " VALUES (%s, %s, %s, %s::vector) ON CONFLICT DO NOTHING",
        (topic_key, model, description_hash, vector_literal(vector)),
    )


def similarities(conn, ids: list[int], model: str, keys: list[str]) -> dict[int, dict[str, float]]:
    """Similarità coseno tra ogni articolo e le descrizioni correnti degli argomenti."""
    rows = conn.execute(
        "SELECT e.article_id, tp.topic_key, 1 - (e.embedding <=> tp.embedding) AS similarity"
        " FROM embeddings e JOIN topic_profiles tp ON tp.model = e.model"
        " WHERE e.model = %s AND e.article_id = ANY(%s)"
        " AND (tp.topic_key || ':' || tp.description_hash) = ANY(%s)",
        (model, ids, keys),
    ).fetchall()
    out: dict[int, dict[str, float]] = {}
    for r in rows:
        out.setdefault(r["article_id"], {})[r["topic_key"]] = float(r["similarity"])
    return out


def save_article_topics(conn, article_ids: list[int], rows: list[tuple]) -> None:
    """Sostituisce gli argomenti degli articoli indicati.

    rows: (article_id, topic_key, similarity, is_primary, assigned_by).
    """
    conn.execute("DELETE FROM article_topics WHERE article_id = ANY(%s)", (article_ids,))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO article_topics (article_id, topic_key, similarity, is_primary, assigned_by)"
            " VALUES (%s, %s, %s, %s, %s)",
            rows,
        )
