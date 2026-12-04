"""Step embed: calcola il vettore di ogni articolo con il modello di embedding (via Ollama)."""
import logging
import time

from .. import db
from ..config import ConfigError
from ..context import Item, RunContext

log = logging.getLogger("rassegna.embed")


def _render(template: str, item: Item) -> str:
    try:
        text = template.format(
            title=item.title, excerpt=item.excerpt, category=item.category, feed=item.feed_title
        )
    except (KeyError, IndexError, ValueError) as exc:
        raise ConfigError(
            f"steps.embed.text non valido ({exc}); campi ammessi: title, excerpt, category, feed"
        ) from exc
    return " ".join(text.split())


def run(ctx: RunContext) -> dict:
    model = ctx.config["models"]["embedding"]
    step = (ctx.config.get("steps") or {}).get("embed") or {}
    template = str(step.get("text", "{title}. {excerpt}"))
    max_chars = int(step.get("max_chars", 1500))
    batch_size = max(1, int(step.get("batch_size", 16)))
    keep_alive = (ctx.config.get("models") or {}).get("keep_alive")

    alive = ctx.alive()
    if not alive:
        return {"model": model, "alive": 0, "already_embedded": 0, "embedded": 0}

    with db.connect() as conn:
        have = db.embedded_ids(conn, [i.id for i in alive], model)
        todo = [i for i in alive if i.id not in have]
        embedded = 0
        dimensions = None
        ollama_seconds = 0.0
        characters = 0
        ctx.report(0, len(todo))
        for start in range(0, len(todo), batch_size):
            chunk = todo[start : start + batch_size]
            texts = [_render(template, i)[:max_chars] for i in chunk]
            chars = sum(len(t) for t in texts)
            t0 = time.monotonic()
            vectors = ctx.ollama.embed(model, texts, keep_alive=keep_alive)
            batch_seconds = time.monotonic() - t0
            for item, vector in zip(chunk, vectors):
                db.insert_embedding(conn, item.id, model, vector)
            conn.commit()
            embedded += len(chunk)
            dimensions = len(vectors[0])
            ollama_seconds += batch_seconds
            characters += chars
            log.info(
                "run %s: embed %s/%s (gruppo da %s in %.1fs, %s caratteri)",
                ctx.run_id, embedded, len(todo), len(chunk), batch_seconds, chars,
            )
            ctx.report(
                embedded, len(todo),
                last_batch_seconds=round(batch_seconds, 1), last_batch_chars=chars,
            )
    return {
        "model": model,
        "alive": len(alive),
        "already_embedded": len(have),
        "embedded": embedded,
        "dimensions": dimensions,
        "ollama_seconds": round(ollama_seconds, 1),
        "characters": characters,
        "chars_per_second": round(characters / ollama_seconds) if ollama_seconds else None,
    }
