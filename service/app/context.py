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
