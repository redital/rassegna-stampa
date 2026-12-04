"""Strutture condivise tra gli step della pipeline."""
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import db
from .clients import MinifluxClient, OllamaClient

log = logging.getLogger("rassegna.context")


@dataclass
class Item:
    id: int
    entry_id: int
    title: str
    url: str
    excerpt: str
    category: str
    feed_title: str
    published_at: datetime | None
    drop_reason: str | None = None
    detail: str | None = None
    # argomenti assegnati: {"topic_key", "similarity", "assigned_by", "is_primary"}
    topics: list = field(default_factory=list)
    # dettaglio dell'assegnazione (metodo, punteggi, vicini, giudizio dell'LLM) per il report
    assignment: dict | None = None

    @property
    def primary_topic(self) -> str | None:
        for t in self.topics:
            if t["is_primary"]:
                return t["topic_key"]
        return None


@dataclass
class RunContext:
    run_id: int
    config: dict
    miniflux: MinifluxClient
    ollama: OllamaClient
    reprocess_hours: float | None = None
    items: list[Item] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    _step: str | None = field(default=None, repr=False)
    _step_started: float = field(default=0.0, repr=False)

    def flush(self) -> None:
        """Scrive nel database le statistiche correnti (per seguire l'avanzamento da /runs/<id>)."""
        try:
            db.update_run_progress(self.run_id, self.stats, self.warnings)
        except Exception:  # noqa: BLE001
            log.exception("run %s: impossibile salvare l'avanzamento", self.run_id)

    def begin_step(self, name: str) -> None:
        self._step = name
        self._step_started = time.monotonic()
        self.stats["progress"] = {
            "step": name,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self.flush()

    def report(self, done: int, total: int, **extra) -> None:
        """Avanzamento dello step in corso: elementi fatti su totale, tempo trascorso e stima."""
        elapsed = time.monotonic() - self._step_started
        rate = done / elapsed if done and elapsed > 0 else None
        self.stats["progress"] = {
            "step": self._step,
            "done": done,
            "total": total,
            "elapsed_seconds": round(elapsed, 1),
            "eta_seconds": round((total - done) / rate) if rate else None,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **extra,
        }
        self.flush()

    def end_step(self) -> None:
        self.stats.pop("progress", None)

    def alive(self) -> list[Item]:
        """Articoli non ancora scartati."""
        return [i for i in self.items if i.drop_reason is None]
