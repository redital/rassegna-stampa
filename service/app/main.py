"""Servizio rassegna.

Autenticazione: tutti gli endpoint tranne /live richiedono l'header X-API-Token
uguale alla variabile d'ambiente API_TOKEN. Se API_TOKEN non è impostato,
le richieste vengono rifiutate.
"""
import logging
import os
import secrets
import threading
from contextlib import asynccontextmanager

import httpx
import psycopg
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, status
from pydantic import BaseModel, Field

from . import db, pipeline, report
from .config import ConfigError, load_config
from .version import __version__

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("rassegna")

API_TOKEN = os.environ.get("API_TOKEN", "")
_run_lock = threading.Lock()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        stale = db.fail_stale_runs()
        if stale:
            log.warning("segnate come fallite %s esecuzioni rimaste in corso", stale)
    except Exception:  # noqa: BLE001
        log.exception("impossibile controllare le esecuzioni interrotte")
    yield


app = FastAPI(title="rassegna-service", lifespan=lifespan)


def require_token(x_api_token: str = Header(default="")) -> None:
    api_token = os.environ.get("API_TOKEN", API_TOKEN)
    if not api_token or not secrets.compare_digest(x_api_token.encode(), api_token.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="token mancante o errato",
        )


router = APIRouter(dependencies=[Depends(require_token)])


# ---- controlli ----

def _check_db() -> str:
    try:
        with db.connect() as conn:
            vector = conn.execute("SELECT 1 AS x FROM pg_extension WHERE extname = 'vector'").fetchone()
        if not vector:
            return "connesso, ma pgvector non risulta installato"
        problems = db.schema_problems()
        return "ok" if not problems else "connesso, ma " + "; ".join(problems)
    except Exception as exc:  # noqa: BLE001
        return f"errore: {exc}"


def _check_http(url: str) -> str:
    if not url:
        return "non configurato"
    try:
        resp = httpx.get(url, timeout=5)
        return "ok" if resp.status_code < 500 else f"errore: HTTP {resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        return f"errore: {exc}"


@app.get("/live")
def live() -> dict:
    """Controllo di vita senza autenticazione (usato dall'healthcheck del container)."""
    return {"status": "ok"}


@router.get("/health")
def health() -> dict:
    miniflux = os.environ.get("MINIFLUX_URL", "")
    ollama = os.environ.get("OLLAMA_URL", "")
    return {
        "version": __version__,
        "database": _check_db(),
        "miniflux": _check_http(f"{miniflux}/healthcheck" if miniflux else ""),
        "ollama": _check_http(f"{ollama}/" if ollama else ""),
    }


@router.get("/config/check")
def config_check() -> dict:
    """Legge pipeline.yaml (con le variabili d'ambiente) e dice se è valido."""
    try:
        cfg = load_config()
    except ConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "ok": True,
        "pipeline": cfg["pipeline"],
        "models": cfg["models"],
        "topics": list(cfg["topics"]),
        "env_overrides": cfg["_env_overrides"],
    }


# ---- esecuzioni ----

class RunRequest(BaseModel):
    reprocess_hours: float | None = Field(
        default=None,
        gt=0,
        description="Per i test: rielabora anche gli articoli raccolti nelle ultime N ore",
    )


def _worker(run_id: int, cfg: dict, reprocess_hours: float | None) -> None:
    try:
        pipeline.execute(run_id, cfg, reprocess_hours)
    except Exception:  # noqa: BLE001
        log.exception("run %s: errore imprevisto", run_id)
    finally:
        _run_lock.release()


@router.post("/run", status_code=202)
def start_run(body: RunRequest | None = None) -> dict:
    missing = [v for v in ("MINIFLUX_URL", "MINIFLUX_API_KEY", "OLLAMA_URL") if not os.environ.get(v)]
    if missing:
        raise HTTPException(status_code=503, detail=f"variabili d'ambiente mancanti: {', '.join(missing)}")
    try:
        cfg = load_config()
    except ConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        problems = db.schema_problems()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"database non raggiungibile: {exc}") from exc
    if problems:
        raise HTTPException(status_code=503, detail="schema del database non aggiornato: " + "; ".join(problems))
    if not _run_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="c'è già un'esecuzione in corso")
    try:
        run_id = db.create_run(cfg)
    except Exception:
        _run_lock.release()
        raise
    reprocess = body.reprocess_hours if body else None
    threading.Thread(target=_worker, args=(run_id, cfg, reprocess), daemon=True).start()
    return {"run_id": run_id, "status": "running"}


@router.get("/runs")
def list_runs() -> list:
    return db.list_runs()


@router.get("/runs/{run_id}")
def get_run(run_id: int) -> dict:
    run = db.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="esecuzione non trovata")
    run["progress"] = (run.get("stats") or {}).get("progress")
    return run


@router.get("/runs/{run_id}/report")
def run_report(
    run_id: int,
    excerpt_chars: int = Query(300, ge=0, le=5000, description="Caratteri di estratto per articolo (0 = omesso)"),
    config: bool = Query(True, description="Include la configurazione usata nell'esecuzione"),
) -> dict:
    """Report input/output di un'esecuzione, in JSON."""
    result = report.build_report(run_id, excerpt_chars=excerpt_chars, include_config=config)
    if result is None:
        raise HTTPException(status_code=404, detail="esecuzione non trovata")
    return result


app.include_router(router)
