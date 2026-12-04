"""L'LLM come giudice sui casi dubbi dell'assegnazione degli argomenti.

Non scrive testo libero: sceglie, tra i soli macro-topic candidati, quali si applicano
(da zero a max_topics) e la risposta è vincolata a uno schema JSON.
Le risposte sono salvate in cache: stesso articolo, stessi candidati, stesso prompt e stesso
modello non richiamano il modello una seconda volta.
"""
import hashlib
import json
import logging
import time
from collections import Counter

import httpx

from .. import db
from ..config import ConfigError

log = logging.getLogger("rassegna.judge")

DEFAULT_PROMPT = """Sei un assistente che classifica notizie per una rassegna stampa personale.

Argomenti candidati (chiave: descrizione):
{candidates}

Notizia
Titolo: {title}
Estratto: {excerpt}

Scegli quali tra gli argomenti candidati descrivono davvero questa notizia (al massimo {max_topics}).
Se nessun argomento è pertinente, restituisci un elenco vuoto.
Rispondi solo con un oggetto JSON con la chiave "topics", che contiene l'elenco delle chiavi scelte."""


def _norm(text) -> str:
    return " ".join(str(text).split())


def _cache_key(model: str, template: str, candidates: list, max_topics: int, max_chars: int) -> str:
    payload = json.dumps([model, template, sorted(candidates), max_topics, max_chars], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def run_jobs(ctx, conn, jobs: list[dict], topics: dict, settings: dict, max_topics: int) -> dict:
    """jobs: dict con "item" e "candidates" [(macro-topic, score)]. Aggiunge a ogni job la chiave "judge"."""
    model = settings.get("model") or ctx.config["models"]["llm"]
    template = str(settings.get("prompt") or DEFAULT_PROMPT)
    max_chars = int(settings.get("max_chars", 800))
    max_calls = int(settings.get("max_calls", 150))
    num_ctx = int(settings.get("num_ctx", 2048))
    timeout = float(settings.get("timeout_seconds", 180))
    keep_alive = (ctx.config.get("models") or {}).get("keep_alive")

    stats: Counter = Counter()
    seconds_total = 0.0
    ctx.report(0, len(jobs))
    for index, job in enumerate(jobs):
        item = job["item"]
        keys = [k for k, _ in job["candidates"]]
        described = [(k, _norm(topics[k]["description"])) for k in keys]
        cache_key = _cache_key(model, template, described, max_topics, max_chars)

        cached = db.get_judgment(conn, item.id, cache_key)
        if cached is not None:
            job["judge"] = {"chosen": list(cached["chosen"]), "cached": True, "seconds": cached["seconds"]}
            stats["cached"] += 1
        elif stats["calls"] >= max_calls:
            job["judge"] = {"error": "limite di chiamate raggiunto", "skipped": True}
            stats["skipped"] += 1
        else:
            try:
                prompt = template.format(
                    candidates="\n".join(f"- {k}: {d}" for k, d in described),
                    title=item.title,
                    excerpt=item.excerpt[:max_chars],
                    max_topics=max_topics,
                )
            except (KeyError, IndexError, ValueError) as exc:
                raise ConfigError(
                    f"steps.assign_topics.llm_judge.prompt non valido ({exc}); campi: candidates, title, excerpt, max_topics"
                ) from exc
            schema = {
                "type": "object",
                "properties": {
                    "topics": {
                        "type": "array",
                        "items": {"type": "string", "enum": keys},
                        "maxItems": max_topics,
                        "uniqueItems": True,
                    }
                },
                "required": ["topics"],
            }
            started = time.monotonic()
            stats["calls"] += 1
            try:
                data = ctx.ollama.chat_json(
                    model, prompt, schema,
                    temperature=0, num_ctx=num_ctx, keep_alive=keep_alive, timeout=timeout,
                )
                chosen = []
                for t in data.get("topics") or []:
                    if t in keys and t not in chosen:
                        chosen.append(t)
                elapsed = time.monotonic() - started
                db.save_judgment(conn, item.id, cache_key, model, keys, chosen, elapsed)
                conn.commit()
                job["judge"] = {"chosen": chosen, "cached": False, "seconds": round(elapsed, 1)}
                seconds_total += elapsed
            except (RuntimeError, httpx.HTTPError, ValueError) as exc:
                elapsed = time.monotonic() - started
                job["judge"] = {"error": f"{type(exc).__name__}: {exc}"[:300], "seconds": round(elapsed, 1)}
                stats["errors"] += 1
                seconds_total += elapsed
                log.warning("run %s: giudice LLM in errore per l'articolo %s: %s", ctx.run_id, item.id, exc)

        job["judge"]["reason"] = job.get("reason")
        job["judge"]["candidates"] = keys
        done = index + 1
        ctx.report(done, len(jobs), llm_calls=stats["calls"], cached=stats["cached"], errors=stats["errors"])
        log.info(
            "run %s: giudice %s/%s (chiamate %s, in cache %s, errori %s)",
            ctx.run_id, done, len(jobs), stats["calls"], stats["cached"], stats["errors"],
        )

    return {
        "model": model,
        "ambiguous": len(jobs),
        "calls": stats["calls"],
        "cached": stats["cached"],
        "errors": stats["errors"],
        "skipped": stats["skipped"],
        "llm_seconds": round(seconds_total, 1),
        "avg_call_seconds": round(seconds_total / stats["calls"], 1) if stats["calls"] else None,
    }
