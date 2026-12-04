"""Esecuzione della pipeline: step in ordine, statistiche, callback verso n8n."""
import logging
import os
import time

import httpx

from . import db
from .clients import MinifluxClient, OllamaClient
from .context import RunContext
from .steps import assign_topics, blacklist, collect, embed
from .version import __version__

log = logging.getLogger("rassegna.pipeline")

# Step implementati finora. Gli altri, se presenti in pipeline.yaml, vengono saltati con un avviso.
IMPLEMENTED = {
    "blacklist": blacklist.run,
    "embed": embed.run,
    "assign_topics": assign_topics.run,
}


def _run_step(ctx: RunContext, name: str, fn) -> None:
    started = time.monotonic()
    log.info("run %s: step %s", ctx.run_id, name)
    ctx.begin_step(name)
    result = fn(ctx)
    result["seconds"] = round(time.monotonic() - started, 2)
    ctx.end_step()
    ctx.stats[name] = result
    ctx.flush()
    log.info("run %s: step %s concluso in %.1fs", ctx.run_id, name, result["seconds"])


def _callback(run_id: int, status: str) -> None:
    url = os.environ.get("N8N_CALLBACK_URL", "").strip()
    if not url:
        return
    try:
        httpx.post(url, json={"run_id": run_id, "status": status}, timeout=10).raise_for_status()
    except Exception:  # noqa: BLE001
        log.exception("run %s: callback verso n8n non riuscita", run_id)


def execute(run_id: int, config: dict, reprocess_hours: float | None = None) -> str:
    ctx = RunContext(
        run_id=run_id,
        config=config,
        miniflux=MinifluxClient(os.environ["MINIFLUX_URL"], os.environ["MINIFLUX_API_KEY"]),
        ollama=OllamaClient(os.environ["OLLAMA_URL"]),
        reprocess_hours=reprocess_hours,
    )
    status, error = "done", None
    ctx.stats["service_version"] = __version__
    try:
        _run_step(ctx, "collect", collect.run)
        for name in config["pipeline"]:
            fn = IMPLEMENTED.get(name)
            if fn is None:
                ctx.warnings.append({"step": name, "message": "step non ancora implementato, saltato"})
                continue
            _run_step(ctx, name, fn)
        db.save_run_articles(run_id, [(i.id, i.drop_reason, i.primary_topic, {"drop_detail": i.detail, "topics": i.topics, "assignment": i.assignment}) for i in ctx.items])
        ctx.stats["alive_at_end"] = len(ctx.alive())
    except Exception as exc:  # noqa: BLE001
        log.exception("run %s: fallita", run_id)
        status, error = "failed", f"{type(exc).__name__}: {exc}"
    finally:
        ctx.miniflux.close()
        ctx.ollama.close()
    db.finish_run(run_id, status, ctx.stats, ctx.warnings, error)
    log.info("run %s: %s", run_id, status)
    _callback(run_id, status)
    return status
