# Rassegna stampa personale

Stack Docker per una rassegna stampa personale generata ogni mattina: Miniflux raccoglie i feed,
un servizio Python seleziona gli articoli (regole, embedding, LLM locale tramite Ollama) e n8n
si occupa di pianificazione e notifiche.

Questo repository contiene solo lo stack della rassegna. Ollama e n8n sono esterni e si raggiungono
tramite le porte che pubblicano sull'host.

```
docker-compose.yml   stack: Postgres+pgvector, Miniflux, servizio Python
db/                  immagine Postgres con script di inizializzazione dei database
service/             servizio Python (per ora solo /live e /health)
.env.example         elenco delle variabili da impostare
```

## Deploy con Portainer

1. Stacks > Add stack > **Repository**: URL del repository, riferimento `refs/heads/main`,
   compose path `docker-compose.yml`.
2. In *Environment variables* imposta almeno: `POSTGRES_PASSWORD`, `MINIFLUX_DB_PASSWORD`,
   `RASSEGNA_DB_PASSWORD`, `MINIFLUX_ADMIN_PASSWORD`, `MINIFLUX_BASE_URL`, `API_TOKEN`, `OLLAMA_URL`.
   Le altre hanno un valore predefinito (vedi `.env.example`).
3. Deploy. La prima build avviene sulla macchina che esegue lo stack e richiede qualche minuto.
4. Accedi a Miniflux (`MINIFLUX_ADMIN_USER` / `MINIFLUX_ADMIN_PASSWORD`), crea una chiave API
   (Impostazioni > Chiavi API), inseriscila in `MINIFLUX_API_KEY` e rifai il deploy.

## Esporre Miniflux con un reverse proxy

Miniflux è pubblicato sull'host alla porta `MINIFLUX_PORT`. Nel reverse proxy
(es. Nginx Proxy Manager) crea un host che inoltra a `http://<IP del server>:<MINIFLUX_PORT>`
e fai coincidere il dominio con `MINIFLUX_BASE_URL`.

## Verifica dei collegamenti

```bash
curl -H "X-API-Token: <API_TOKEN>" http://<IP del server>:<SERVICE_PORT>/health
```

Risposta attesa: `{"database":"ok","miniflux":"ok","ollama":"ok"}`.
La stessa chiamata si può fare da n8n (nodo HTTP Request con l'header `X-API-Token`).

## Raggiungere Ollama e n8n dal servizio

Il servizio ha `host.docker.internal` configurato verso l'host, quindi in `OLLAMA_URL`
e `N8N_CALLBACK_URL` puoi scrivere `http://host.docker.internal:<porta>` invece dell'IP.
Perché funzioni, la porta di destinazione deve essere pubblicata su `0.0.0.0` o sull'IP dell'host,
non solo su `127.0.0.1`. Se hai un firewall sull'host, deve consentire il traffico dalla rete Docker.

## Note

- `db/init/10-databases.sh` gira solo al **primo avvio a volume vuoto**. Se il primo avvio fallisce
  (password sbagliate, per esempio), elimina il volume `pgdata` dello stack prima di riprovare.
- Evita caratteri speciali nelle password del database: finiscono negli URL di connessione e nello script SQL.
- `MINIFLUX_TAG` è su `latest` per partire: a stack stabile conviene fissare una versione.
- Con Postgres 18 o successivo cambia il punto di mount del volume
  (`/var/lib/postgresql` invece di `/var/lib/postgresql/data`).
- Le porte di Miniflux e del servizio sono pubblicate su `0.0.0.0` per default: usa `MINIFLUX_BIND_ADDR`
  e `SERVICE_BIND_ADDR` per limitarle a un indirizzo specifico. L'API del servizio richiede comunque il token.
- I file YAML di configurazione stanno sull'host in `CONFIG_DIR_HOST` (default `/srv/rassegna/config`),
  montata in sola lettura nel servizio.
