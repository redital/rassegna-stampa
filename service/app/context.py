"""Strutture condivise tra gli step della pipeline."""
from dataclasses import dataclass, field
from datetime import datetime

from .clients import MinifluxClient, OllamaClient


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

    def alive(self) -> list[Item]:
        """Articoli non ancora scartati."""
        return [i for i in self.items if i.drop_reason is None]
