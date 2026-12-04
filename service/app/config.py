"""Caricamento e validazione della configurazione (YAML + variabili d'ambiente).

Il file pipeline.yaml viene riletto a ogni esecuzione, quindi le modifiche hanno effetto
senza riavviare il servizio. Ogni valore si può sovrascrivere con una variabile d'ambiente
RASSEGNA__<PERCORSO> (percorso in maiuscolo, "__" come separatore), es.
RASSEGNA__MODELS__LLM=qwen2.5:3b oppure RASSEGNA__STEPS__EMBEDDING_CUT__MAX_INPUT=80.
Il valore è letto come YAML, quindi numeri, booleani e liste funzionano.
"""
import os
from pathlib import Path

import yaml

ENV_PREFIX = "RASSEGNA__"

KNOWN_STEPS = (
    "blacklist",
    "embed",
    "assign_topics",
    "dedup",
    "embedding_cut",
    "llm_score",
    "select",
    "fetch_fulltext",
    "deliver",
)


class ConfigError(Exception):
    """Errore nella configurazione, con un messaggio comprensibile."""


def _apply_env_overrides(cfg: dict) -> list[str]:
    applied = []
    for name, raw in sorted(os.environ.items()):
        if not name.startswith(ENV_PREFIX):
            continue
        path = [p for p in name[len(ENV_PREFIX):].lower().split("__") if p]
        if not path:
            continue
        try:
            value = yaml.safe_load(raw)
        except yaml.YAMLError:
            value = raw
        node = cfg
        for key in path[:-1]:
            nxt = node.get(key)
            if not isinstance(nxt, dict):
                nxt = {}
                node[key] = nxt
            node = nxt
        node[path[-1]] = value
        applied.append(name)
    return applied


def validate(cfg: dict) -> None:
    problems = []

    models = cfg.get("models") or {}
    for key in ("embedding", "llm"):
        if not isinstance(models.get(key), str) or not models[key].strip():
            problems.append(f"models.{key} mancante")

    pipeline = cfg.get("pipeline")
    if not isinstance(pipeline, list) or not pipeline:
        problems.append("pipeline deve essere un elenco di step")
    else:
        for step in pipeline:
            if step not in KNOWN_STEPS:
                problems.append(f"step sconosciuto in pipeline: {step!r}")

    topics = cfg.get("topics")
    if not isinstance(topics, dict) or not topics:
        problems.append("topics mancante")
    else:
        for key, topic in topics.items():
            if not isinstance(topic, dict) or not str(topic.get("description", "")).strip():
                problems.append(f"topics.{key}.description mancante")
                continue
            min_score = topic.get("min_score")
            if min_score is not None and not isinstance(min_score, (int, float)):
                problems.append(f"topics.{key}.min_score deve essere un numero")

    subtopics = cfg.get("subtopics") or {}
    if not isinstance(subtopics, dict):
        problems.append("subtopics deve essere una mappa sotto-topic: macro-topic")
    elif isinstance(topics, dict):
        for sub, macro in subtopics.items():
            if macro not in topics:
                problems.append(f"subtopics.{sub}: macro-topic sconosciuto {macro!r}")

    assign = (cfg.get("steps") or {}).get("assign_topics") or {}
    if assign.get("method", "auto") not in ("auto", "knn", "similarity"):
        problems.append("steps.assign_topics.method deve essere auto, knn o similarity")
    knn = assign.get("knn") or {}
    for key in ("k", "min_examples", "max_topics"):
        if key in knn and not (isinstance(knn[key], int) and knn[key] >= 1):
            problems.append(f"steps.assign_topics.knn.{key} deve essere un intero >= 1")
    for key in ("min_score", "max_drop_from_top", "weight_power"):
        if key in knn and not isinstance(knn[key], (int, float)):
            problems.append(f"steps.assign_topics.knn.{key} deve essere un numero")
    judge = assign.get("llm_judge") or {}
    if judge.get("on_error", "keep_knn") not in ("keep_knn", "drop"):
        problems.append("steps.assign_topics.llm_judge.on_error deve essere keep_knn o drop")

    window = (cfg.get("collection") or {}).get("window", "since_last_run")
    if window != "since_last_run" and not (isinstance(window, str) and window.startswith("hours:")):
        problems.append("collection.window deve essere since_last_run oppure hours:<N>")

    if problems:
        raise ConfigError("; ".join(problems))


def load_config() -> dict:
    path = Path(os.environ.get("CONFIG_DIR", "/config")) / "pipeline.yaml"
    if not path.is_file():
        raise ConfigError(f"file di configurazione non trovato: {path}")
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML non valido in {path}: {exc}") from exc
    if not isinstance(cfg, dict):
        raise ConfigError(f"{path} deve contenere una mappa YAML")
    extra = path.parent / "subtopics.yaml"
    if extra.is_file():
        try:
            mapping = yaml.safe_load(extra.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"YAML non valido in {extra}: {exc}") from exc
        if not isinstance(mapping, dict):
            raise ConfigError(f"{extra} deve contenere una mappa sotto-topic: macro-topic")
        cfg["subtopics"] = {**(cfg.get("subtopics") or {}), **mapping}
    cfg["_env_overrides"] = _apply_env_overrides(cfg)
    validate(cfg)
    return cfg
