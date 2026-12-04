"""Step assign_topics: assegna a ogni articolo uno o più macro-topic.

Ordine di precedenza:
1. Se la categoria Miniflux è elencata in topics.<x>.categories, l'argomento è quello (deterministico).
2. Altrimenti, con il metodo "knn": si cercano i k esempi etichettati più simili, ogni sotto-topic è
   riportato al suo macro-topic (dizionario "subtopics") e lo score del macro-topic tiene conto di
   similarità e numero di vicini. Passano i macro-topic con score >= min_score, al massimo max_topics,
   e con distacco dal primo <= max_drop_from_top (0 = nessun limite). Nei casi dubbi (miglior score
   appena sopra la soglia, o candidati molto vicini) un LLM sceglie tra i soli candidati.
3. Con il metodo "similarity" (o "auto" finché gli esempi sono pochi): similarità con la descrizione
   di ciascun macro-topic >= min_similarity.

In tutti i casi, se un argomento ha require_any (regex) l'argomento resta solo se compare in titolo + estratto.
Un articolo senza argomenti viene scartato (no_topic), con il motivo in drop_detail.
"""
import hashlib
import logging
import re
from collections import Counter, defaultdict

from .. import db
from ..config import ConfigError
from ..context import RunContext
from . import judge, knn

log = logging.getLogger("rassegna.assign_topics")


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
    cfg = ctx.config
    model = cfg["models"]["embedding"]
    topics = cfg["topics"]
    mapping = {str(k): str(v) for k, v in (cfg.get("subtopics") or {}).items()}
    step = (cfg.get("steps") or {}).get("assign_topics") or {}
    knn_cfg = step.get("knn") or {}
    judge_cfg = step.get("llm_judge") or {}

    diagnostics = bool(step.get("diagnostics", True))
    min_similarity = float(step.get("min_similarity", 0.45))
    k = int(knn_cfg.get("k", 7))
    power = float(knn_cfg.get("weight_power", 1.0))
    min_score = float(knn_cfg.get("min_score", 0.20))
    max_topics = int(knn_cfg.get("max_topics", 3))
    max_drop = float(knn_cfg.get("max_drop_from_top", 0))
    min_examples = int(knn_cfg.get("min_examples", 30))
    judge_enabled = bool(judge_cfg.get("enabled", True))
    gray_margin = float(judge_cfg.get("gray_margin", 0.05))
    close_margin = float(judge_cfg.get("close_margin", 0.03))
    max_candidates = int(judge_cfg.get("max_candidates", 4))
    on_error = str(judge_cfg.get("on_error", "keep_knn"))

    require = {key: _compile_any(key, t.get("require_any")) for key, t in topics.items()}
    by_category: dict[str, list[str]] = defaultdict(list)
    for key, topic in topics.items():
        for category in topic.get("categories") or []:
            by_category[str(category).lower()].append(key)

    alive = ctx.alive()
    if not alive:
        return {"model": model, "items": 0}

    with db.connect() as conn:
        subtopics = sorted(mapping)
        mapped_examples = db.count_examples(conn, model, subtopics) if subtopics else 0
        wanted = str(step.get("method", "auto"))
        if wanted == "auto":
            method = "knn" if mapped_examples >= min_examples else "similarity"
        else:
            method = wanted
        if method == "knn" and mapped_examples == 0:
            raise ConfigError("assign_topics.method è knn ma non ci sono esempi con un sotto-topic mappato")

        macros_without_examples: list[str] = []
        if method == "knn":
            with_examples = {
                mapping[r["subtopic"]] for r in db.examples_summary(conn, model) if r["subtopic"] in mapping
            }
            macros_without_examples = sorted(set(topics) - with_examples)
            if macros_without_examples:
                ctx.warnings.append({
                    "step": "assign_topics",
                    "message": "macro-topic senza esempi (il k-NN non può assegnarli): " + ", ".join(macros_without_examples),
                })

        fixed_by_item = {i.id: by_category.get(i.category.lower()) for i in alive}
        free_ids = [i.id for i in alive if not fixed_by_item[i.id]]

        sims: dict[int, dict[str, float]] = {}
        profiles_created = 0
        neighbors: dict[int, list[dict]] = {}
        if method == "similarity":
            keys, profiles_created = _ensure_profiles(conn, ctx, topics, model)
            conn.commit()
            sims = db.similarities(conn, [i.id for i in alive], model, keys)
        else:
            neighbors = db.knn_neighbors(conn, free_ids, model, k, subtopics)

        # ---- fase 1: candidati per ogni articolo ----
        entries = []
        feed_stats: dict[str, dict] = defaultdict(lambda: {"n": 0, "top1": Counter(), "top_score": []})
        without_embedding = 0
        for item in alive:
            entry = {"item": item, "cands": [], "reason": None, "ranked": [], "drop_detail": None}
            fixed = fixed_by_item[item.id]
            if fixed:
                s = sims.get(item.id, {})
                entry["cands"] = [(key, s.get(key), "category") for key in fixed]
                entry["drop_detail"] = "require_any"
                item.assignment = {"method": "category"}
            elif method == "similarity":
                s = sims.get(item.id, {})
                if not s:
                    without_embedding += 1
                if diagnostics and s:
                    best_topic, best = max(s.items(), key=lambda kv: kv[1])
                    fs = feed_stats[item.feed_title or "(senza feed)"]
                    fs["n"] += 1
                    fs["top1"][best_topic] += 1
                    fs["top_score"].append(best)
                entry["cands"] = [(key, v, "embedding") for key, v in s.items() if v >= min_similarity]
                entry["drop_detail"] = "below_min_similarity"
                item.assignment = {
                    "method": "similarity",
                    "similarities": {key: round(v, 3) for key, v in sorted(s.items(), key=lambda kv: -kv[1])[:5]},
                }
            else:
                nb = neighbors.get(item.id, [])
                if not nb:
                    without_embedding += 1
                scores, counts = knn.score_macros(nb, mapping, k, power)
                selected = knn.select_topics(scores, min_score, max_topics, max_drop)
                entry["cands"] = [(m, s, "knn") for m, s in selected]
                entry["drop_detail"] = "no_neighbors" if not nb else "below_min_score"
                entry["ranked"] = knn.candidates_above(scores, min_score, max_candidates)
                if judge_enabled:
                    entry["reason"] = knn.ambiguity(scores, min_score, gray_margin, close_margin)
                item.assignment = {
                    "method": "knn",
                    "scores": {m: round(s, 3) for m, s in knn.rank(scores)[:5]},
                    "neighbor_counts": counts,
                    "neighbors": [
                        {"subtopic": n["subtopic"], "similarity": round(n["similarity"], 3)} for n in nb
                    ],
                }
                if diagnostics:
                    fs = feed_stats[item.feed_title or "(senza feed)"]
                    fs["n"] += 1
                    ranked_all = knn.rank(scores)
                    fs["top1"][ranked_all[0][0] if ranked_all else "(nessuno)"] += 1
                    fs["top_score"].append(ranked_all[0][1] if ranked_all else 0.0)
            entries.append(entry)

        # ---- fase 2: il giudice LLM sui casi dubbi ----
        judge_stats = None
        jobs = [
            {"item": e["item"], "candidates": e["ranked"], "reason": e["reason"], "entry": e}
            for e in entries
            if e["reason"] and e["ranked"]
        ]
        if jobs:
            judge_stats = judge.run_jobs(ctx, conn, jobs, topics, judge_cfg, max_topics)
            for job in jobs:
                entry, result = job["entry"], job["judge"]
                entry["item"].assignment["judge"] = result
                if "chosen" in result:
                    score_of = dict(entry["ranked"])
                    chosen = sorted(result["chosen"], key=lambda t: -score_of[t])[:max_topics]
                    entry["cands"] = [(t, score_of[t], "knn_llm") for t in chosen]
                    if not chosen:
                        entry["drop_detail"] = "llm_rejected"
                elif on_error == "drop":
                    entry["cands"] = []
                    entry["drop_detail"] = "llm_error"
            if judge_stats["errors"] or judge_stats["skipped"]:
                ctx.warnings.append({
                    "step": "assign_topics",
                    "message": f"giudice LLM: {judge_stats['errors']} errori, {judge_stats['skipped']} saltati per il limite di chiamate",
                })

        # ---- fase 3: filtro require_any, argomento prevalente, salvataggio ----
        dropped = 0
        assigned_by: Counter = Counter()
        by_topic: Counter = Counter()
        primary_by_topic: Counter = Counter()
        drop_details: Counter = Counter()
        rows = []
        for entry in entries:
            item, cands = entry["item"], entry["cands"]
            text = f"{item.title} {item.excerpt}"
            kept = [c for c in cands if not require[c[0]] or any(rx.search(text) for rx in require[c[0]])]
            detail = entry["drop_detail"]
            if cands and not kept:
                detail = "require_any"
            if not kept:
                item.drop_reason = "no_topic"
                item.detail = detail
                drop_details[detail or "?"] += 1
                dropped += 1
                continue
            score_key = lambda c: -1.0 if c[1] is None else c[1]  # noqa: E731
            primary = max(kept, key=score_key)[0]
            for key, score, how in sorted(kept, key=lambda c: -score_key(c)):
                item.topics.append({
                    "topic_key": key,
                    "similarity": None if score is None else round(float(score), 4),
                    "assigned_by": how,
                    "is_primary": key == primary,
                })
                rows.append((item.id, key, score, key == primary, how))
                assigned_by[how] += 1
                by_topic[key] += 1
                primary_by_topic[key] += int(key == primary)

        db.save_article_topics(conn, [i.id for i in alive], rows)

    report = {
        "method": method,
        "method_configured": wanted,
        "model": model,
        "items": len(alive),
        "assigned": len(alive) - dropped,
        "dropped_no_topic": dropped,
        "drop_details": dict(drop_details),
        "without_embedding": without_embedding,
        "assignments_by_method": dict(assigned_by),
        "assignments_by_topic": dict(by_topic),
        "primary_by_topic": dict(primary_by_topic),
    }
    if method == "similarity":
        report.update({"min_similarity": min_similarity, "profiles_created": profiles_created})
    else:
        report.update({
            "examples": mapped_examples, "k": k, "min_score": min_score,
            "max_topics": max_topics, "max_drop_from_top": max_drop,
            "macro_topics_without_examples": macros_without_examples,
        })
    report["examples_mapped"] = mapped_examples
    report["min_examples_for_knn"] = min_examples
    if judge_stats is not None:
        report["llm_judge"] = judge_stats
    if diagnostics:
        report["by_feed"] = {
            feed: {
                "n": fs["n"],
                "top1": dict(fs["top1"].most_common()),
                "top1_score": {
                    "p10": _quantile(sorted(fs["top_score"]), 0.1),
                    "median": _quantile(sorted(fs["top_score"]), 0.5),
                    "p90": _quantile(sorted(fs["top_score"]), 0.9),
                },
            }
            for feed, fs in sorted(feed_stats.items())
            if fs["top_score"]
        }
    return report
