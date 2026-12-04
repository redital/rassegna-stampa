"""Client HTTP per Miniflux e Ollama."""
import json

import httpx


class MinifluxClient:
    def __init__(self, base_url: str, api_key: str, timeout: float = 30) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"X-Auth-Token": api_key},
            timeout=timeout,
        )

    def close(self) -> None:
        self._client.close()

    def iter_entries(self, after_entry_id=None, after_ts=None, page_size: int = 100):
        """Restituisce le voci in ordine di id crescente, a pagine."""
        last = after_entry_id
        while True:
            params = {"order": "id", "direction": "asc", "limit": page_size}
            if last:
                params["after_entry_id"] = last
            elif after_ts is not None:
                params["after"] = int(after_ts.timestamp())
            resp = self._client.get("/v1/entries", params=params)
            if resp.status_code == 401:
                raise RuntimeError("Miniflux ha rifiutato la chiave API (MINIFLUX_API_KEY)")
            resp.raise_for_status()
            batch = resp.json().get("entries") or []
            yield from batch
            if len(batch) < page_size:
                return
            last = batch[-1]["id"]


class OllamaClient:
    def __init__(self, base_url: str, timeout: float = 600) -> None:
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def embed(self, model: str, texts: list[str], keep_alive: str | None = None) -> list[list[float]]:
        payload = {"model": model, "input": texts}
        if keep_alive:
            payload["keep_alive"] = keep_alive
        resp = self._client.post("/api/embed", json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Ollama /api/embed: HTTP {resp.status_code}: {resp.text[:300]}")
        vectors = resp.json().get("embeddings")
        if not vectors or len(vectors) != len(texts):
            raise RuntimeError("Ollama ha restituito un numero di vettori inatteso")
        return vectors

    def chat_json(
        self,
        model: str,
        prompt: str,
        schema: dict,
        *,
        temperature: float = 0,
        num_ctx: int = 2048,
        keep_alive: str | None = None,
        timeout: float | None = None,
    ) -> dict:
        """Una domanda al modello con risposta vincolata a uno schema JSON."""
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "format": schema,
            "options": {"temperature": temperature, "num_ctx": num_ctx},
        }
        if keep_alive:
            payload["keep_alive"] = keep_alive
        kwargs = {"timeout": timeout} if timeout else {}
        resp = self._client.post("/api/chat", json=payload, **kwargs)
        if resp.status_code >= 400:
            raise RuntimeError(f"Ollama /api/chat: HTTP {resp.status_code}: {resp.text[:300]}")
        content = (resp.json().get("message") or {}).get("content", "")
        try:
            data = json.loads(content)
        except ValueError as exc:
            raise RuntimeError(f"risposta del modello non in JSON: {content[:200]!r}") from exc
        if not isinstance(data, dict):
            raise RuntimeError(f"risposta del modello inattesa: {content[:200]!r}")
        return data
