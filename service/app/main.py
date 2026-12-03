"""Servizio rassegna: scheletro minimale.

Per ora serve solo a verificare che i collegamenti dello stack funzionino
(database con pgvector, Miniflux, Ollama). La pipeline vera arriva dopo.

Autenticazione: tutti gli endpoint tranne /live richiedono l'header X-API-Token
uguale alla variabile d'ambiente API_TOKEN. Se API_TOKEN non è impostato,
le richieste vengono rifiutate.
"""
import os
import secrets

import httpx
import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, status

app = FastAPI(title="rassegna-service")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
MINIFLUX_URL = os.environ.get("MINIFLUX_URL", "")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "")
API_TOKEN = os.environ.get("API_TOKEN", "")


def require_token(x_api_token: str = Header(default="")) -> None:
    if not API_TOKEN or not secrets.compare_digest(
        x_api_token.encode(), API_TOKEN.encode()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="token mancante o errato",
        )


def _check_db() -> str:
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=5) as conn:
            row = conn.execute(
                "SELECT (SELECT 1 FROM pg_extension WHERE extname = 'vector'),"
                " to_regclass('public.articles')"
            ).fetchone()
        if not row[0]:
            return "connesso, ma pgvector non risulta installato"
        if not row[1]:
            return "connesso, ma lo schema non è stato applicato"
        return "ok"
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


@app.get("/health", dependencies=[Depends(require_token)])
def health() -> dict:
    return {
        "database": _check_db(),
        "miniflux": _check_http(f"{MINIFLUX_URL}/healthcheck" if MINIFLUX_URL else ""),
        "ollama": _check_http(f"{OLLAMA_URL}/" if OLLAMA_URL else ""),
    }
