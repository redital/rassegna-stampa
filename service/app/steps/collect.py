"""Raccolta degli articoli da Miniflux (step implicito, sempre eseguito per primo)."""
from collections import Counter
from datetime import datetime, timedelta, timezone

from .. import db
from ..config import ConfigError
from ..context import Item, RunContext
from ..textutil import html_to_text

EXCERPT_STORE_CHARS = 2000
CURSOR_KEY = "miniflux_cursor"


def _parse_dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def run(ctx: RunContext) -> dict:
    cfg = ctx.config.get("collection") or {}
    max_age = float(cfg.get("max_age_hours", 48))
    max_entries = int(cfg.get("max_entries", 1000))
    exclude = {str(c).lower() for c in cfg.get("exclude_categories") or []}
    window = str(cfg.get("window", "since_last_run"))

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=max_age)
    use_cursor = window == "since_last_run"
    if use_cursor:
        start_ts = cutoff
    elif window.startswith("hours:"):
        try:
            start_ts = now - timedelta(hours=float(window.split(":", 1)[1]))
        except ValueError as exc:
            raise ConfigError(f"collection.window non valido: {window!r}") from exc
    else:
        raise ConfigError(f"collection.window non valido: {window!r}")

    counts: Counter = Counter()
    with db.connect() as conn:
        cursor = db.get_state(conn, CURSOR_KEY) if use_cursor else None
        max_id = cursor
        for entry in ctx.miniflux.iter_entries(
            after_entry_id=cursor, after_ts=None if cursor else start_ts
        ):
            counts["fetched"] += 1
            max_id = max(max_id or 0, entry["id"])

            published = _parse_dt(entry.get("published_at"))
            feed = entry.get("feed") or {}
            category = (feed.get("category") or {}).get("title") or ""
            if published and published < cutoff:
                counts["skipped_old"] += 1
            elif category.lower() in exclude:
                counts["skipped_category"] += 1
            else:
                inserted = db.insert_article(
                    conn,
                    {
                        "entry_id": entry["id"],
                        "feed_id": feed.get("id"),
                        "feed_title": feed.get("title"),
                        "category": category,
                        "title": (entry.get("title") or "").strip() or entry.get("url") or "(senza titolo)",
                        "url": entry.get("url") or "",
                        "excerpt": html_to_text(entry.get("content") or "")[:EXCERPT_STORE_CHARS],
                        "published_at": published,
                    },
                )
                if inserted:
                    counts["inserted"] += 1

            if counts["fetched"] >= max_entries:
                counts["truncated"] = 1
                ctx.warnings.append(
                    {"step": "collect", "message": f"raggiunto il limite di {max_entries} voci: il resto alla prossima esecuzione"}
                )
                break

        if use_cursor and max_id:
            db.set_state(conn, CURSOR_KEY, max_id)

        if ctx.reprocess_hours:
            rows = db.recent_articles(conn, ctx.reprocess_hours)
        else:
            rows = db.pending_articles(conn, max_age)

    ctx.items = [
        Item(
            id=r["id"],
            entry_id=r["entry_id"],
            title=r["title"],
            url=r["url"],
            excerpt=r["excerpt"] or "",
            category=r["category"] or "",
            feed_title=r["feed_title"] or "",
            published_at=r["published_at"],
        )
        for r in rows
    ]
    by_category = Counter(i.category or "(nessuna)" for i in ctx.items)
    return {
        **counts,
        "items": len(ctx.items),
        "by_category": dict(sorted(by_category.items())),
        "cursor": max_id,
        "reprocess_hours": ctx.reprocess_hours,
    }
