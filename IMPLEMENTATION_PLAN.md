# Implementation Plan

> **Stato revisione:** 3 dicembre 2026.
> **Legenda:** `[x]` = implementato e verificato nel codice; `[ ]` = da implementare; `[ ]` con nota **Parziale** = parte del lavoro è già presente ma manca il requisito di produzione.
> La revisione ha verificato il codice reale (`app/`, `Dockerfile`, `docker-compose.yml`, `observability/`) e non solo il piano storico.

---

## Milestone 1 - Infrastructure

### Tasks

* [x] Initialize Python project — implementato tramite `requirements.txt` (nota di revisione: nel repository non è presente `pyproject.toml`/`poetry.lock`, quindi la gestione non è Poetry).
* [x] Configure Python
* [ ] Configure Ruff — nota di revisione: non è presente alcuna configurazione Ruff (`pyproject.toml`, `ruff.toml` o `.ruff.toml`) nel repository; da aggiungere.
* [x] Configure Docker files
* [x] Configure process manager (uvicorn)
* [x] Configure environment management

### Acceptance Criteria

* Backend starts correctly
* Configuration loaded
* Health endpoint available

---

## Milestone 2 - Mongo Integration

### Tasks

* [x] Mongo connection
* [x] Dataset repository
* [x] Incremental dataset query
* [x] Deleted dataset query

### Acceptance Criteria

* Datasets retrieved successfully

---

## Milestone 3 - Ollama Integration

### Tasks

* [x] Configure Ollama client
* [x] Embedding service
* [x] Chat service
* [x] Batch embedding support

### Acceptance Criteria

* Embedding generation works
* LLM responses generated

---

## Milestone 4 - ChromaDB Integration

### Tasks

* [x] Chroma client
* [x] Collection manager
* [x] Tenant collection resolver
* [x] Upsert service
* [x] Delete service

### Acceptance Criteria

* Vectors stored and retrieved

---

## Milestone 5 - Ingestion Pipeline

### Tasks

* [x] Dataset extractor
* [x] Semantic enricher
* [x] Recursive crawler
* [x] Payload builder
* [x] Chunking engine
* [x] Embedding generation
* [x] Chroma upsert

### Acceptance Criteria

* Full ingestion completed

---

## Milestone 6 - Retrieval Pipeline

### Tasks

* [x] Query embedding generation
* [x] Metadata filtering
* [x] Similarity search
* [x] Reranking service
* [x] Context assembly

### Acceptance Criteria

* Relevant datasets returned

---

## Milestone 7 - LLM Generation

### Tasks

* [x] Prompt templates
* [x] Context injection
* [x] Conversation memory
* [x] No-result workflow
* [x] Prompt engineering refinement:
  * **System Instructions (Catalog/Data)**: vincoli anti-allucinazione rafforzati (link consentiti solo dal contesto), estrazione esplicita di formati/licenze e output formattato a elenco puntato.
  * **NBS Prompt Alignment**: risolta discrepanza su word-count (150-200 parole uniformato su `NBS_INSTRUCTIONS` e `NBS_DECISION_REMINDER`), decisione esplicita `RELEVANT:` e link inline obbligatori.
  * **Query Rewriter (`_REWRITE_PROMPT`)**: normalizzazione in inglese per embedding ChromaDB, inclusione sinonimi open data e rephrasing positivo dei vincoli (rimozione negazioni).
  * **No-Result Architecture**: prompt unificato con separazione system/user per API chat Ollama, divieto link inventati e recupero coerente di entità dalla cronologia.
  * **Language Preservation**: direttiva di lingua (`_language_directive`) in testa al prompt di sistema per garantire risposte sempre nella lingua della domanda originale.
  * **Guardrail applicativi**: rimozione/sostituzione dei link inventati (`invented_links`, `ensure_links`) e fallback deterministico sulle risorse più vicine (`list_resources`).

### Acceptance Criteria

* Hallucination-safe responses (zero link inventati)
* Strict adherence to word count and resource constraints
* Consistent response language matching user input

---

## Milestone 8 - Multi-Tenant Support

### Tasks

* [x] Tenant resolver (`app/common/guards/tenant_guard.py`)
* [x] Collection routing
* [x] Isolation tests
* [x] TTL/retention GDPR per conversazioni e feedback (`expiresAt` su MongoDB)

### Acceptance Criteria

* No cross-tenant leakage

---

## Milestone 9 - Monitoring

### Tasks

* [x] Structured logging (structlog)
* [x] Metrics collection (`GET /metrics`)
* [x] Feedback collection (`POST /chat/feedback` con contatori)
* [x] OpenTelemetry (traces/metrics/logs) con exporter OTLP/HTTP
* [x] Langfuse self-hosted per tracing chat/retrieval/ingestion
* [x] Prometheus exporter opzionale (`OTEL_METRICS_EXPORTER=prometheus`)
* [x] SLO e regole di alert definite in `observability/slo.yaml`

### Acceptance Criteria

* Metrics visible
* Feedback persisted

---

## Milestone 10 - Validation

### Tasks

* [x] Golden dataset creation
* [ ] RAGAS evaluation
* [x] Performance testing
* [x] Load testing

### Acceptance Criteria

* Precision targets achieved
* Performance targets achieved

---

# Production Readiness (post-prototype)

Le seguenti milestone raccolgono gli interventi emersi dall'analisi del codice per portare il prototipo in **produzione aziendale multi-utente**. Ogni punto è verificato rispetto allo stato attuale del repository.

---

## Milestone 11 - Sicurezza e Autenticazione (bloccante per la produzione)

### Tasks

* [x] **Sostituire `ADMIN_TOKEN` condiviso con OAuth2 / Keycloak JWT reale**
  * **Fatto:** `app/auth.py` ora espone `get_current_user` / `require_admin_user`. I token Keycloak sono validati e `sub`, ruoli e tenant vengono letti dai claim. `POST /chat`, `GET/DELETE /chat/{conversation_id}` usano `UserContext` (`user_id` = `sub`, `tenant_id` = claim `tenant_id`), non più `request.userId` o il token admin come identità.
  * `AUTH_MODE` supporta `both` (Keycloak + `ADMIN_TOKEN` fallback per sviluppo), `keycloak` (solo JWT, produzione) e `admin_token` (legacy).
  * In modalità admin fallback l'utente è il fisso `admin`; il tenant resta risolvibile da `X-Tenant-Id`/default solo per quel fallback di sviluppo.
* [x] **Eliminare la decodifica JWT senza verifica della firma**
  * **Fatto:** rimosso il ramo `verify_signature: False`. La verifica usa JWKS (`KEYCLOAK_ISSUER` + `KEYCLOAK_JWKS_URL`, derivato dall'issuer) con cache e rotazione chiavi (`PyJWKClient`, `lifespan=300`), oppure una `KEYCLOAK_PUBLIC_KEY` statica.
  * Sono validati firma, `exp`, `iat`, `iss`, `aud` (opzionale via `KEYCLOAK_AUDIENCE`), `sub` e il claim tenant. `validate_auth_configuration()` blocca l'avvio se `AUTH_MODE=keycloak` non ha issuer/verifier.
  * Aggiunta la dipendenza `cryptography` a `requirements.txt`.
* [x] **Proteggere gli endpoint oggi esposti senza autenticazione**
  * **Fatto:** `GET /admin/ingestion/status` e `GET /metrics` richiedono il ruolo `ADMIN` (o `ADMIN_TOKEN`); `GET /models`, `POST /chat/feedback` richiedono un utente autenticato; `GET /users/me` restituisce i claim reali (`id`, `roles`, `tenantId`). `POST /admin/ingestion/run` usa `require_admin_user`. `/health` resta pubblico.
  * Il feedback ora salva anche `userId` e `tenantId` del chiamante.
* [x] **CORS, HTTPS, segreti e container non-root**
  * **Fatto — CORS:** `CORS_ORIGINS` ora è vuoto di default (solo same-origin); `CORS_ALLOW_CREDENTIALS` è configurabile e `validate_cors_configuration()` blocca l'avvio se si combina `*` con credenziali. Metodi e header consentiti sono espliciti.
  * **Fatto — Reverse proxy:** aggiunto `nginx` in `docker-compose.yml` con configurazione `deploy/nginx/nginx.conf`: TLS (443 + redirect da 80), HTTP/2, HSTS e security headers, `limit_req` per IP su `/chat`, `/chat/feedback` e `/admin/`, `limit_conn` e timeout dedicati.
  * **Fatto — Segreti:** rimossa la dipendenza da `.env.test`; il compose usa un env file esterno (`APP_ENV_FILE`, default `.env`, già gitignored). `.env.production` e i certificati TLS sono ignorati. Vault/Docker secrets restano l'opzione consigliata per l'infrastruttura.
  * **Fatto — Container non-root:** `Dockerfile` crea l'utente `app` (UID/GID 10001), copia i file con `--chown=app:app` e gira con `USER app`; il compose usa `read_only: true`, `tmpfs: /tmp` e `no-new-privileges:true`.
  * **Test:** aggiunti `tests/test_security_config.py` per CORS, Dockerfile, compose e Nginx.

### Acceptance Criteria

* Nessun endpoint applicativo accessibile senza un JWT Keycloak valido (tranne `/health`/`/ready`).
* Firma JWT sempre verificata; token scaduto, audience errata o `kid` sconosciuto → 401.
* Ruoli applicati: un utente non `ADMIN` non può accedere a `/admin/*` né a `/metrics`.
* CORS limitato ai domini autorizzati; traffico solo HTTPS davanti al proxy.
* Container eseguito con utente non-root e nessun segreto in chiaro nei file versionati.

---

## Milestone 12 - Concorrenza e Prestazioni Multi-Utente

### Tasks

* [ ] **Rimuovere le chiamate bloccanti dall'event loop `async` di FastAPI**
  * **ChromaDB sincrono:** `app/chroma/client.py:2,13-17` usa `chromadb.HttpClient` sincrono; `app/retrieval/vector_search/searcher.py:48` chiama `collection.query(...)` direttamente dentro `generate_answer`, bloccando il worker finché Chroma non risponde. **Da fare:** incapsulare in `asyncio.to_thread(...)` o passare a un client asincrono dedicato.
  * **Reranker CPU-bound:** `app/retrieval/reranker/reranker.py:21-25,61` esegue `CrossEncoder.predict(...)` in modo sincrono; `app/common/utils/reranker_encoder.py:9-26` carica il modello lazy alla prima query. **Da fare:** eseguire il predict in un thread pool (`asyncio.to_thread`) o su microservizio/API remota dedicata, con preload del modello allo startup.
* [ ] **Riutilizzare il connection pool HTTP verso l'LLM**
  * In `app/ollama/client.py` ogni chiamata apre e chiude un nuovo `httpx.AsyncClient()`: `generate_embedding` (`:130`), `generate_completion` (`:272`), `generate_batch_embeddings` (`:376` e `:436`), `list_models` (`:54`). Ogni volta si rifà handshake TCP/TLS verso TensorX/Ollama.
  * **Da fare:** client condiviso con pool persistente e limiti configurati (`httpx.Limits`, `max_connections`, `max_keepalive_connections`), chiusura controllata nel lifespan.
* [ ] **Scalare a più worker rimuovendo lo stato in-memory**
  * `Dockerfile:19` avvia Uvicorn con un solo worker.
  * `_status` dell'ingestion è in RAM di processo (`app/ingestion/service.py:136-152`).
  * `_metrics` è in RAM di processo (`app/main.py:169-174`).
  * **Da fare:** spostare lo stato ingestion su Redis/MongoDB, usare metriche Prometheus/OpenTelemetry aggregate, poi aumentare `--workers` o le repliche.
* [ ] **Separare l'ingestion in un worker dedicato**
  * Oggi `POST /admin/ingestion/run` avvia `ingest_tenant` con `asyncio.create_task` dentro il server della chat (`app/main.py:289`).
  * **Da fare:** spostare l'ingestion in un container/job separato (worker Celery/ARQ o CronJob Kubernetes) per non degradare la latenza della chat durante elaborazioni di migliaia di record.

### Acceptance Criteria

* Sotto carico concorrente la latenza della chat non cresce per effetto di Chroma o del reranker bloccanti.
* Un solo pool HTTP condiviso e limitato verso il provider LLM.
* Più worker/repliche possono girare senza perdere o duplicare stato di ingestion/metriche.
* Un run di ingestion non rallenta né satura il processo che serve la chat.

---

## Milestone 13 - Resilienza, Error Handling e Qualità UX

### Tasks

* [ ] **Gestire `429 Rate Limit`, timeout differenziati e circuit breaker**
  * In `app/ollama/client.py:79-110` `_post_with_retry` considera transitori solo gli errori `>= 500` (`:88`): i `429 Too Many Requests` falliscono subito senza retry né backoff.
  * `REQUEST_TIMEOUT` (`app/ollama/client.py:30`) ha `read=1200.0` (20 minuti): inadatto alla chat.
  * **Da fare:** timeout brevi e differenziati per chat (es. 30-45s), embedding e ingestion; retry sui `429` rispettando `Retry-After` con backoff esponenziale e jitter; semaforo di concorrenza verso l'API LLM esterna; circuit breaker per rispondere rapidamente durante un outage del provider.
* [ ] **Streaming SSE per le risposte della chat**
  * Oggi l'utente attende 5-15 secondi senza vedere nulla finché la risposta completa non è pronta (`POST /chat` restituisce un JSON unico).
  * **Da fare:** endpoint streaming `text/event-stream` (es. `StreamingResponse`), gestione dei token parziali, eventi di errore/termine e integrazione con i guardrail sui link.
* [ ] **Front-end aziendale reale**
  * La pagina servita è `app/static/index.html` (diagnostica): campo "Admin token" (`:416`), rendering con `textContent` (`:509`) che lascia visibili i markdown (`**...**`), nessun elenco conversazioni.
  * Esiste `app/idra_chatbot_frontend.html` con una sidebar cronologia, ma è locale (`localStorage`), usa ancora un "Bearer token" manuale (`:340`) e non è servita dall'app.
  * **Da fare:**
    * login SSO Keycloak (Authorization Code + PKCE) al posto del campo token;
    * rendering Markdown sicuro con sanitizzazione XSS (es. `marked` + `DOMPurify`);
    * elenco laterale delle conversazioni dell'utente tramite `GET /conversations` + `GET/DELETE /chat/{conversation_id}`.

### Acceptance Criteria

* I `429` vengono ritentati rispettando `Retry-After`; nessun timeout di 20 minuti sulle richieste chat.
* In caso di outage del provider il servizio risponde in modo controllato (circuit breaker) invece di accumulare richieste.
* La risposta compare in streaming e il markdown è renderizzato in modo sicuro.
* Login SSO funzionante e cronologia conversazioni recuperabile dal backend.

---

## Milestone 14 - Dati, Continuità Operativa e Osservabilità

### Tasks

* [x] **Persistenza ChromaDB**
  * `docker-compose.yml:46-58` configura il volume persistente `chromadb_data` montato su `/data`.
* [ ] **Backup, snapshot, retention e ripristino testato per MongoDB, MySQL e ChromaDB**
  * **Da fare:** volumi persistenti gestiti, snapshot/backup automatici schedulati, policy di retention e procedure di restore testate per tutti i DB (MongoDB e MySQL sono esterni al compose).
* [ ] **Alta affidabilità dei database**
  * **Da fare:** replica/failover per MongoDB e MySQL, healthcheck dei DB, limiti di connessione e procedure di disaster recovery documentate.
* [ ] **Healthcheck separati (`/live` vs `/ready`)**
  * Oggi esiste solo `GET /health` (`app/main.py:176`) che interroga tutti i servizi esterni (incluso TensorX/Ollama `/models`) a ogni check.
  * **Da fare:** `/live` leggero (solo processo vivo) per Kubernetes/liveness e `/ready` per la prontezza delle dipendenze (Mongo/Chroma/MySQL/Ollama), con timeout brevi e senza far fallire il liveness per un servizio esterno.
* [x] **Osservabilità OpenTelemetry completa lato applicazione**
  * `app/observability/otel.py` configura Resource, W3C propagation, semantic conventions GenAI/HTTP/DB, exporter OTLP/HTTP per traces/metrics/logs, Prometheus opzionale e auto-instrumentazione `httpx`/`pymongo`/`pymysql`.
  * `app/observability/tracing.py` integra Langfuse (chat, retrieval, ingestion, score).
* [x] **SLO e alert definiti**
  * `observability/slo.yaml` contiene budget token mensile, soglie P95/P99, error rate, retrieval, ingestion, export e regole di alert.
* [ ] **Cablaggio operativo di dashboard e alert**
  * **Da fare:** collector OTLP + Prometheus + Grafana + Alertmanager realmente attivi, dashboard per errori 5xx, latenza P95, retrieval quality, consumo token/budget giornaliero e alert collegati a `slo.yaml`.
* [x] **Load test eseguito**
  * Milestone 10 marca "Load testing" come completato.
* [ ] **Tuning post load test**
  * **Da fare:** ripetere il load test (es. `k6` o `Locust` con 20-100 utenti concorrenti reali) dopo le modifiche di concorrenza (M12) per tarare numero di worker, limiti del connection pool, semaforo LLM e quota API del provider.

### Acceptance Criteria

* Backup e restore testati con RPO/RTO documentati.
* `/live` e `/ready` distinguono correttamente processo vivo e dipendenze pronte.
* Dashboard e alert operativi su latenza, errori, token/budget.
* Load test post-ottimizzazioni con report e parametri di scala definiti.

---

## Milestone 15 - Go-Live Checklist

* [ ] Autenticazione Keycloak obbligatoria su tutti gli endpoint applicativi e verifica firma JWT attiva.
* [ ] CORS ristretto, HTTPS terminato dal proxy, rate limiting attivo, container non-root, segreti in Vault/Secret Manager.
* [ ] ChromaDB e reranker non bloccanti; pool HTTP LLM condiviso; gestione `429`/`Retry-After` e circuit breaker.
* [ ] Stato ingestion/metriche fuori processo; ingestion su worker separato; più worker/repliche validate.
* [ ] Frontend con SSO, markdown sanitizzato e cronologia conversazioni da backend.
* [ ] Backup/restore DB testati; `/live` e `/ready` presenti; dashboard e alert collegati.
* [ ] RAGAS evaluation completata e soglie di precisione/recall soddisfatte.
* [ ] Load test post-ottimizzazioni superato con i parametri di scala target.

---

# Definition of Done

A release is considered complete when:

* All milestones pass acceptance criteria
* Retrieval precision validated
* Tenant isolation validated
* RAGAS evaluation completed
* Monitoring operational
* All Milestone 11-15 go-live items completed and verified in a staging environment
