"""Step embed: calcola il vettore di ogni articolo con il modello di embedding (via Ollama)."""
from .. import db
from ..config import ConfigError
from ..context import Item, RunContext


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

    alive = ctx.alive()
    if not alive:
        return {"model": model, "alive": 0, "already_embedded": 0, "embedded": 0}

    with db.connect() as conn:
        have = db.embedded_ids(conn, [i.id for i in alive], model)
        todo = [i for i in alive if i.id not in have]
        embedded = 0
        dimensions = None
        for start in range(0, len(todo), batch_size):
            chunk = todo[start : start + batch_size]
            texts = [_render(template, i)[:max_chars] for i in chunk]
            vectors = ctx.ollama.embed(model, texts)
            for item, vector in zip(chunk, vectors):
                db.insert_embedding(conn, item.id, model, vector)
            conn.commit()
            embedded += len(chunk)
            dimensions = len(vectors[0])
    return {
        "model": model,
        "alive": len(alive),
        "already_embedded": len(have),
        "embedded": embedded,
        "dimensions": dimensions,
    }
