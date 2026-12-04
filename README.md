# Rassegna stampa personale

Stack Docker per una rassegna stampa personale generata ogni mattina: Miniflux raccoglie i feed,
un servizio Python seleziona gli articoli (regole, embedding, LLM locale tramite Ollama) e n8n
si occupa di pianificazione e notifiche.

Questo repository contiene solo lo stack della rassegna. Ollama e n8n sono esterni e si raggiungono
tramite le porte che pubblicano sull'host.

```
docker-compose.yml   stack: Postgres+pgvector, Miniflux, servizio Python
db/                  immagine Postgres: script di inizializzazione e schema SQL (db/schema)
service/             servizio Python (raccolta, blacklist, embedding, assegnazione argomenti con k-NN e giudice LLM; gli altri step arrivano dopo)
config.example/      esempio di configurazione della pipeline (pipeline.yaml)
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

## Schema del database

Lo schema è in `db/schema/001_schema.sql` e viene applicato da `db/init/20-schema.sh` solo al
**primo avvio a volume vuoto**. Su un volume già inizializzato non parte da solo: dopo aver
ridistribuito lo stack (l'immagine del database va ricostruita), applicalo a mano dalla console
del container `rassegna-db`:

```bash
psql -v ON_ERROR_STOP=1 -U rassegna -d rassegna -f /opt/rassegna/schema/001_schema.sql
```

I comandi sono ripetibili (`IF NOT EXISTS`), quindi rilanciarlo non fa danni. L'endpoint `/health`
segnala se lo schema risulta applicato.

## Configurazione della pipeline

Copia `config.example/pipeline.yaml` in `CONFIG_DIR_HOST` (default `/srv/rassegna/config`) come
`pipeline.yaml` e adattalo. Il file viene riletto a ogni esecuzione, senza riavviare nulla.
Ogni valore si può sovrascrivere con una variabile d'ambiente `RASSEGNA__<PERCORSO>`
(es. `RASSEGNA__STEPS__EMBED__BATCH_SIZE=8`). Gli step ancora non implementati restano nell'elenco
e vengono saltati con un avviso.

## Esecuzione manuale

Tutte le chiamate richiedono l'header `X-API-Token`.

```bash
H="X-API-Token: <API_TOKEN>"; U=http://<IP del server>:<SERVICE_PORT>

curl -H "$H" $U/config/check                      # la configurazione è valida?
curl -X POST -H "$H" $U/run                       # avvia una esecuzione (risponde subito con run_id)
curl -H "$H" $U/runs/<run_id>                     # stato, statistiche per step, avvisi, errore
                                                  # mentre gira: campo "progress" (step, fatti/totale, tempo, stima)
curl -H "$H" $U/runs                              # ultime esecuzioni
curl -H "$H" -o report.json $U/runs/<run_id>/report   # report input/output in JSON (vedi sotto)

# per i test: rielabora anche gli articoli raccolti nelle ultime 24 ore
curl -X POST -H "$H" -H "Content-Type: application/json" -d '{"reprocess_hours": 24}' $U/run
```

Ogni articolo entra in una sola esecuzione conclusa con successo: se un'esecuzione fallisce, gli articoli
raccolti restano in attesa e vengono ripresi dalla successiva. Una sola esecuzione alla volta.

## Seguire l'avanzamento

Durante un'esecuzione `GET /runs/<id>` mostra `progress`: lo step in corso, gli elementi fatti sul totale,
il tempo trascorso, una stima del tempo rimasto e, per l'embedding, durata e caratteri dell'ultimo gruppo.
Gli stessi dati compaiono nei log del servizio. A fine esecuzione il report contiene anche
`ollama_seconds`, `characters` e `chars_per_second` dello step embed, utili per capire se il tempo
dipende dalla lunghezza dei testi.

## Report input/output

`GET /runs/<id>/report` restituisce un JSON con:

- `run`: stato, durata, versione del servizio che l'ha eseguita;
- `funnel`: articoli raccolti, scartati (con il conteggio per motivo), rimasti, selezionati;
- `steps`: le statistiche di ogni step (tempi, conteggi, similarità per feed...);
- `warnings` e, se non lo escludi, `config`: la configurazione YAML usata in quell'esecuzione;
- `articles`: una voce per articolo, con i dati in ingresso (feed, categoria, titolo, URL, data, estratto)
  e l'esito (argomenti con similarità e metodo, argomento prevalente, punteggi, selezionato, motivo di
  scarto, posizione, eventuale feedback).

Parametri facoltativi: `excerpt_chars` (default 300, `0` per ometterlo), `config=false` per escludere la configurazione.
Il dettaglio è salvato per esecuzione, quindi due report sugli stessi articoli (ad esempio con soglie diverse)
si possono confrontare per `article_id`.

Le migrazioni 002, 003 e 004 vanno applicate a mano sui database già inizializzati (vedi "Schema del database").
`/health` e `POST /run` segnalano se ne manca una.

## Assegnazione degli argomenti: k-NN e giudice LLM

`steps.assign_topics.method`: `auto` (default), `knn` o `similarity`. Con `auto` si usa il k-NN quando gli
esempi con un sotto-topic mappato sono almeno `knn.min_examples`, altrimenti la somiglianza con le descrizioni.

**Score.** Per un articolo si prendono i `k` esempi più simili. Lo score di un macro-topic è la somma delle
similarità (elevate a `weight_power`) dei vicini che appartengono a quel macro-topic, divisa per `k`: cresce con
la similarità e con il numero di vicini. Passano i macro-topic con score >= `min_score`, al massimo `max_topics`;
con `max_drop_from_top` > 0 si scartano quelli che distano dal primo più di quel valore (0 = nessun limite).
Nella tabella `article_topics` la colonna `similarity` contiene questo score.

**Giudice LLM** (`llm_judge`). Si chiama solo nei casi dubbi: il miglior score è in `[min_score, min_score +
gray_margin)` oppure due candidati distano meno di `close_margin`. Il modello sceglie tra i soli candidati sopra la
soglia (può scartarli tutti) con una risposta vincolata a JSON. Le risposte sono in cache (articolo, candidati,
prompt, modello), `max_calls` limita le chiamate per esecuzione, `on_error` decide cosa fare se il modello non risponde.

**Come si parte**

1. Con nessun esempio, `auto` usa le descrizioni. Lancia qualche esecuzione per avere articoli.
2. `GET /examples/propose?k=20&hours=168` raggruppa gli articoli per somiglianza (k-means): per ogni gruppo
   dimensione, coesione, feed, macro-topic attuali, titoli d'esempio e `article_ids`.
3. Definisci i sotto-topic nel dizionario `subtopics` (in `pipeline.yaml` o in `subtopics.yaml` accanto) e
   aggiungi gli esempi con `POST /examples`.
4. Quando gli esempi mappati raggiungono `min_examples`, `auto` passa al k-NN. Un macro-topic senza esempi non può
   essere assegnato dal k-NN: il report e un avviso lo segnalano.

```bash
# esempi da articoli già nel database e da frasi libere
curl -X POST -H "$H" -H "Content-Type: application/json" $U/examples -d '{"source":"manual","examples":[
  {"subtopic":"tech:domotica","article_ids":[12,15,31]},
  {"subtopic":"politica:elezioni","texts":["Il governo convoca le elezioni anticipate"]}]}'

curl -H "$H" $U/examples/summary                  # conteggi per sotto-topic e macro-topic, k-NN attivo?
curl -X DELETE -H "$H" "$U/examples?subtopic=tech:domotica"   # oppure ?source=... oppure ?all=true
```

I sotto-topic non presenti in `subtopics` vengono rifiutati (422) salvo `?allow_unmapped=true`.
Un articolo non conta mai come vicino di sé stesso, anche se è tra gli esempi.
