"""Report input/output di un'esecuzione: per ogni articolo cosa è entrato e cosa ne è uscito."""
from collections import Counter

from . import db


def build_report(run_id: int, excerpt_chars: int = 300, include_config: bool = True) -> dict | None:
    run = db.get_run_full(run_id)
    if run is None:
        return None

    rows = db.run_articles_report(run_id)
    feedback_by_article: dict[int, list] = {}
    for f in db.feedback_latest_for([r["article_id"] for r in rows]):
        feedback_by_article.setdefault(f["article_id"], []).append(
            {"topic_key": f["topic_key"], "label": f["label"], "created_at": f["created_at"]}
        )

    drops: Counter = Counter()
    selected = 0
    alive = 0
    articles = []
    for r in rows:
        detail = r["detail"] or {}
        if r["drop_reason"]:
            drops[r["drop_reason"]] += 1
        else:
            alive += 1
        selected += int(bool(r["selected"]))
        article = {
            "article_id": r["article_id"],
            "miniflux_entry_id": r["miniflux_entry_id"],
            "feed": r["feed_title"],
            "category": r["miniflux_category"],
            "title": r["title"],
            "url": r["url"],
            "published_at": r["published_at"],
            "topics": detail.get("topics", []),
            "primary_topic": r["topic_key"],
            "assignment": detail.get("assignment"),
            "scores": detail.get("scores", []),
            "selected": bool(r["selected"]),
            "drop_reason": r["drop_reason"],
            "drop_detail": detail.get("drop_detail"),
            "rank": r["rank"],
            "feedback": feedback_by_article.get(r["article_id"], []),
        }
        if excerpt_chars > 0:
            article["excerpt"] = (r["excerpt"] or "")[:excerpt_chars]
        articles.append(article)

    stats = run["stats"] or {}
    started, finished = run["started_at"], run["finished_at"]
    result = {
        "run": {
            "id": run["id"],
            "status": run["status"],
            "complete": finished is not None,
            "started_at": started,
            "finished_at": finished,
            "duration_seconds": round((finished - started).total_seconds(), 1) if finished else None,
            "error": run["error"],
            "service_version": stats.get("service_version"),
        },
        "funnel": {
            "collected": len(rows),
            "dropped": sum(drops.values()),
            "alive_at_end": alive,
            "selected": selected,
            "drops_by_reason": dict(drops),
        },
        "steps": {k: v for k, v in stats.items() if k not in ("progress", "service_version")},
        "warnings": run["warnings"],
    }
    if include_config:
        result["config"] = run["config"]
    result["articles"] = articles
    return result
