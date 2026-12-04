"""Step assign_topics: assegna a ogni articolo uno o più argomenti.

- Se la categoria Miniflux dell'articolo è elencata in topics.<x>.categories, l'argomento è
  quello (assegnazione deterministica) e non si guardano gli embedding.
- Altrimenti l'articolo riceve ogni argomento la cui descrizione ha similarità coseno
  >= min_similarity (una sola soglia per tutti). L'argomento prevalente è il più simile.
- Se un argomento ha require_any (regex), l'argomento resta solo se almeno una compare in
  titolo + estratto, in entrambi i casi.
- Un articolo senza argomenti viene scartato (motivo: no_topic).

Il report contiene, per ogni feed, quale argomento prevale e con quale similarità: serve a
tarare min_similarity e a controllare che le descrizioni degli argomenti funzionino.
"""
import hashlib
import re
from collections import Counter, defaultdict

from .. import db
from ..config import ConfigError
from ..context import RunContext


def _normalize(text) -> str:
    return " ".join(str(text).split())


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _compile_any(topic_key: str, patterns) -> list:
    compiled = []
    for pattern in patterns or []:
        try:
            compiled.append(re.compile(str(pattern), re.IGNORECASE))
        except re.error as exc:
            raise ConfigError(f"topics.{topic_key}.require_any: regex non valida {pattern!r}: {exc}") from exc
    return compiled


def _quantile(sorted_values: list[float], q: float) -> float:
    idx = min(len(sorted_values) - 1, max(0, round(q * (len(sorted_values) - 1))))
    return round(sorted_values[idx], 3)


def _ensure_profiles(conn, ctx: RunContext, topics: dict, model: str) -> tuple[list[str], int]:
    """Calcola (se mancano) i vettori delle descrizioni correnti. Restituisce le chiavi e quante ne ha create."""
    wanted = {}
    for key, topic in topics.items():
        description = _normalize(topic["description"])
        wanted[f"{key}:{_hash(description)}"] = (key, description)
    existing = db.profile_keys(conn, model)
    missing = [(k, v) for k, v in wanted.items() if k not in existing]
    if missing:
        keep_alive = (ctx.config.get("models") or {}).get("keep_alive")
        vectors = ctx.ollama.embed(model, [desc for _, (_, desc) in missing], keep_alive=keep_alive)
        for (composite, (key, _)), vector in zip(missing, vectors):
            db.insert_profile(conn, key, model, composite.split(":", 1)[1], vector)
    return list(wanted), len(missing)


def run(ctx: RunContext) -> dict:
    model = ctx.config["models"]["embedding"]
    topics = ctx.config["topics"]
    step = (ctx.config.get("steps") or {}).get("assign_topics") or {}
    min_similarity = float(step.get("min_similarity", 0.45))
    diagnostics = bool(step.get("diagnostics", True))

    require = {key: _compile_any(key, t.get("require_any")) for key, t in topics.items()}
    by_category: dict[str, list[str]] = defaultdict(list)
    for key, topic in topics.items():
        for category in topic.get("categories") or []:
            by_category[str(category).lower()].append(key)

    alive = ctx.alive()
    if not alive:
        return {"model": model, "min_similarity": min_similarity, "items": 0}

    with db.connect() as conn:
        keys, profiles_created = _ensure_profiles(conn, ctx, topics, model)
        conn.commit()
        sims = db.similarities(conn, [i.id for i in alive], model, keys)

        no_embedding = 0
        dropped = 0
        assigned_by = Counter()
        by_topic = Counter()
        primary_by_topic = Counter()
        feed_stats: dict[str, dict] = defaultdict(lambda: {"n": 0, "top1": Counter(), "top1_sim": []})
        rows = []

        for item in alive:
            sim = sims.get(item.id, {})
            if not sim:
                no_embedding += 1

            if diagnostics and sim:
                best_topic, best_sim = max(sim.items(), key=lambda kv: kv[1])
                fs = feed_stats[item.feed_title or "(senza feed)"]
                fs["n"] += 1
                fs["top1"][best_topic] += 1
                fs["top1_sim"].append(best_sim)

            fixed = by_category.get(item.category.lower())
            if fixed:
                candidates = [(k, sim.get(k), "category") for k in fixed]
            else:
                candidates = [(k, v, "embedding") for k, v in sim.items() if v >= min_similarity]

            text = f"{item.title} {item.excerpt}"
            candidates = [
                c for c in candidates
                if not require[c[0]] or any(rx.search(text) for rx in require[c[0]])
            ]
            if not candidates:
                item.drop_reason = "no_topic"
                dropped += 1
                continue

            primary = max(candidates, key=lambda c: -1.0 if c[1] is None else c[1])[0]
            for key, similarity, how in sorted(candidates, key=lambda c: -1.0 if c[1] is None else -c[1]):
                is_primary = key == primary
                item.topics.append(
                    {"topic_key": key, "similarity": similarity, "assigned_by": how, "is_primary": is_primary}
                )
                rows.append((item.id, key, similarity, is_primary, how))
                assigned_by[how] += 1
                by_topic[key] += 1
                primary_by_topic[key] += int(is_primary)

        db.save_article_topics(conn, [i.id for i in alive], rows)

    report = {
        "model": model,
        "min_similarity": min_similarity,
        "profiles_created": profiles_created,
        "items": len(alive),
        "assigned": len(alive) - dropped,
        "dropped_no_topic": dropped,
        "without_embedding": no_embedding,
        "assignments_by_method": dict(assigned_by),
        "assignments_by_topic": dict(by_topic),
        "primary_by_topic": dict(primary_by_topic),
    }
    if diagnostics:
        report["by_feed"] = {
            feed: {
                "n": fs["n"],
                "top1": dict(fs["top1"].most_common()),
                "top1_similarity": {
                    "p10": _quantile(sorted(fs["top1_sim"]), 0.1),
                    "median": _quantile(sorted(fs["top1_sim"]), 0.5),
                    "p90": _quantile(sorted(fs["top1_sim"]), 0.9),
                },
            }
            for feed, fs in sorted(feed_stats.items())
        }
    return report
