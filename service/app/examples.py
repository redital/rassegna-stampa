"""Gestione degli esempi etichettati per il classificatore k-NN, e proposta di sotto-topic (clustering)."""
import hashlib
import json
from collections import Counter

import numpy as np

from . import db
from .clients import OllamaClient


class ExamplesError(Exception):
    """Errore di validazione, mostrato all'utente (HTTP 422)."""


def _model(config: dict) -> str:
    return config["models"]["embedding"]


def add_examples(config: dict, ollama: OllamaClient | None, source: str, items: list[dict], allow_unmapped: bool) -> dict:
    mapping = config.get("subtopics") or {}
    model = _model(config)
    unknown = sorted({it["subtopic"] for it in items if it["subtopic"] not in mapping})
    if unknown and not allow_unmapped:
        raise ExamplesError(
            "sotto-topic non presenti in subtopics: " + ", ".join(unknown)
            + " (aggiungili al dizionario oppure usa allow_unmapped=true)"
        )

    added = duplicates = 0
    missing_embedding: list[int] = []
    texts: list[tuple[str, str]] = []
    with db.connect() as conn:
        for it in items:
            ids = list(dict.fromkeys(it.get("article_ids") or []))
            if ids:
                found, new = db.add_article_examples(conn, it["subtopic"], source, ids, model)
                added += new
                duplicates += len(found) - new
                missing_embedding += [i for i in ids if i not in set(found)]
            for text in it.get("texts") or []:
                if text.strip():
                    texts.append((it["subtopic"], " ".join(text.split())))
        if texts:
            if ollama is None:
                raise ExamplesError("per gli esempi da testo serve OLLAMA_URL")
            vectors = ollama.embed(model, [t for _, t in texts])
            for (subtopic, text), vector in zip(texts, vectors):
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
                if db.add_text_example(conn, subtopic, source, text, digest, model, vector):
                    added += 1
                else:
                    duplicates += 1
    return {
        "added": added,
        "duplicates": duplicates,
        "missing_embedding": missing_embedding,
        "unmapped_subtopics": unknown,
    }


def summary(config: dict) -> dict:
    mapping = config.get("subtopics") or {}
    model = _model(config)
    min_examples = int(((config.get("steps") or {}).get("assign_topics") or {}).get("knn", {}).get("min_examples", 30))
    with db.connect() as conn:
        rows = db.examples_summary(conn, model)
    by_subtopic: dict[str, dict] = {}
    by_macro: Counter = Counter()
    unmapped: Counter = Counter()
    for r in rows:
        entry = by_subtopic.setdefault(r["subtopic"], {"macro": mapping.get(r["subtopic"]), "count": 0, "sources": {}})
        entry["count"] += r["n"]
        entry["sources"][r["source"]] = r["n"]
        if r["subtopic"] in mapping:
            by_macro[mapping[r["subtopic"]]] += r["n"]
        else:
            unmapped[r["subtopic"]] += r["n"]
    mapped_total = sum(by_macro.values())
    return {
        "model": model,
        "mapped_examples": mapped_total,
        "min_examples_for_knn": min_examples,
        "knn_active_with_auto": mapped_total >= min_examples,
        "by_macro": dict(by_macro),
        "by_subtopic": by_subtopic,
        "unmapped_subtopics": dict(unmapped),
        "macro_topics_without_examples": sorted(set(config["topics"]) - set(by_macro)),
    }


def delete(config: dict, source: str | None, subtopic: str | None) -> int:
    with db.connect() as conn:
        return db.delete_examples(conn, _model(config), source, subtopic)


# ---- proposta di sotto-topic con il clustering ----

def _kmeans(x: np.ndarray, k: int, seed: int, iterations: int = 40):
    """k-means sferico (vettori normalizzati, similarità = prodotto scalare), inizializzazione k-means++."""
    rng = np.random.default_rng(seed)
    n = len(x)
    centers = [x[rng.integers(n)]]
    dist = 1 - x @ centers[0]
    for _ in range(1, k):
        weights = np.clip(dist, 0, None) ** 2
        total = weights.sum()
        idx = rng.choice(n, p=weights / total) if total > 0 else rng.integers(n)
        centers.append(x[idx])
        dist = np.minimum(dist, 1 - x @ x[idx])
    c = np.stack(centers)
    labels = np.full(n, -1)
    for _ in range(iterations):
        new = (x @ c.T).argmax(axis=1)
        if (new == labels).all():
            break
        labels = new
        for j in range(k):
            members = x[labels == j]
            if len(members):
                center = members.mean(axis=0)
                norm = np.linalg.norm(center)
                if norm > 0:
                    c[j] = center / norm
    return labels, c


def propose_clusters(config: dict, k: int, hours: float, samples: int, seed: int, limit: int = 3000) -> dict:
    model = _model(config)
    with db.connect() as conn:
        rows = db.embeddings_for_clustering(conn, model, hours, limit)
        if len(rows) < max(k, 2):
            raise ExamplesError(f"articoli con embedding insufficienti per {k} gruppi: {len(rows)}")
        x = np.array([json.loads(r["embedding"]) for r in rows], dtype=np.float32)
        norms = np.linalg.norm(x, axis=1, keepdims=True)
        x = x / np.where(norms == 0, 1, norms)
        primary = db.primary_topics_for(conn, [r["article_id"] for r in rows])

    labels, centers = _kmeans(x, k, seed)
    clusters = []
    for j in range(k):
        idx = np.where(labels == j)[0]
        if len(idx) == 0:
            continue
        sims = x[idx] @ centers[j]
        order = idx[np.argsort(-sims)]
        members = [rows[i] for i in order]
        votes = Counter(primary[m["article_id"]] for m in members if m["article_id"] in primary)
        clusters.append({
            "cluster": j,
            "size": len(idx),
            "cohesion": round(float(sims.mean()), 3),
            "feeds": dict(Counter(m["feed_title"] or "(senza feed)" for m in members).most_common(4)),
            "current_macro_topics": dict(votes.most_common(4)),
            "sample_titles": [m["title"] for m in members[:samples]],
            "article_ids": [m["article_id"] for m in members],
        })
    clusters.sort(key=lambda c: -c["size"])
    return {"model": model, "articles": len(rows), "k": k, "hours": hours, "seed": seed, "clusters": clusters}
