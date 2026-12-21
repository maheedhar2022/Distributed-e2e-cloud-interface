# IMPLEMENTATION_PLAN.md — APEX EventHub

**Project:** Distributed Edge-to-Cloud Asynchronous Event Ingestion & Reconciliation Bus  
**Lifecycle Scope:** Local Development → Local Deployment → Local Testing (AWS Cloud Deployment prepared, not executed)

---

## Architecture & Emulation Strategy

- **Local AWS Emulator:** **Moto Server (`moto[server]`)** running on `http://127.0.0.1:5000` (local Python execution) or `http://moto:5000` (Docker Compose). Moto is Apache-2.0 open-source, requires no account or `LOCALSTACK_AUTH_TOKEN`, and provides faithful local emulation of SQS (including DLQs & redrive policies), DynamoDB (including conditional writes and transactions), S3, and SNS.
- **Execution Mode:** Local Python `.venv` processes (Moto Server, Flask/Waitress, Reconciliation Worker, Edge Simulators, Pytest, Locust), plus complete Docker Compose + Gunicorn + Nginx artifacts for containerized Linux/EC2 readiness.

---

## Phased Execution Plan

### Phase 1 — Environment Setup
- Verify Python 3.11.5, pip, Git, Node.js, npm, Docker, Docker Compose, WSL2, AWS CLI.
- Create isolated `.venv` with `flask`, `pydantic`, `boto3`, `moto[server]`, `pytest`, `locust`, `waitress`, `gunicorn`, `python-dotenv`, `requests`.
- Produce `ENVIRONMENT_SETUP.md` and `IMPLEMENTATION_PLAN.md`, `ARCHITECTURE.md`, `REQUIREMENTS_TRACEABILITY.md`, `PROGRESS.md`.

### Phase 2 — Project Initialization
- Create modular directory layout:
  - `app/` (application factory, config, auth, schemas, routes, services, worker, reconciliation)
  - `simulators/` (distributed edge device simulator CLI & scenarios)
  - `infra/` (idempotent AWS resource initialization & verification scripts)
  - `templates/` & `static/` (APEX EventHub dashboard)
  - `tests/` (unit, integration, end-to-end tests)
  - `benchmarks/` (Locust load tests & exported reports)
  - `docker/` & root containerization files (`Dockerfile`, `docker-compose.yml`, `nginx/`)
- Create `requirements.txt`, `.env.example`, `.gitignore`, `README.md`.

### Phase 3 — Versioned Event Schema
- Implement `app/schemas/events.py` using Pydantic v2 (`v1.0` contract).
- Enforce UTC timestamps, schema version validation, UUID/string event IDs, device IDs, event types, non-negative sequence numbers, typed sensor payloads, and optional metadata.
- Provide valid and invalid example payloads and unit tests (`tests/test_schemas.py`).

### Phase 4 — Distributed Edge Client Simulation
- Implement `simulators/edge_simulator.py` supporting multiple independent devices, configurable rates, temperature/humidity/pressure/battery telemetry, persistent SQLite/JSONL local offline buffer, and exponential backoff with jitter.
- Support all failure modes: duplicates, malformed payloads, delayed timestamps, out-of-order sequences, network interruptions, and CLI/config-driven scenarios.

### Phase 5 — Flask Backend & REST API
- Implement Flask application factory (`app/__init__.py`) with request IDs, structured JSON logging, request size limits, API-key auth (`X-API-Key`) for edge ingestion, and dashboard/admin endpoints.
- Endpoints: `/health`, `/api/v1/events` (POST returns 202 only after SQS enqueue; GET lists/searches), `/api/v1/events/<event_id>`, `/api/v1/devices`, `/api/v1/devices/<device_id>`, `/api/v1/stats`, `/api/v1/reconciliations`, `/api/v1/queues`, `/api/v1/audit-logs`, `/api/v1/benchmarks`, `/api/v1/simulate`.

### Phase 6 — Local AWS Infrastructure
- Implement `infra/init_aws.py` (idempotent) to create:
  - SQS DLQ (`apex-events-dlq`) and main queue (`apex-events-queue`) with visibility timeout, long polling (`WaitTimeSeconds=10`), retention, and redrive policy (`maxReceiveCount=3`).
  - DynamoDB tables: `apex-events`, `apex-device-state`, `apex-processing-attempts`, `apex-reconciliations`, `apex-audit-logs`.
  - S3 bucket `apex-eventhub-archive` with prefixes `raw/`, `rejected/`, `failed/`, `benchmarks/`.
  - SNS topic `apex-eventhub-alerts` with local SQS/HTTP-log subscription for verifiable delivery.
- Enforce local-mode safeguards (`APP_ENV=local` requires `AWS_ENDPOINT_URL` and dummy credentials, blocking accidental real AWS calls).

### Phase 7 — Asynchronous Processing & Reconciliation Engine
- Implement `app/worker/processor.py` and `app/reconciliation/engine.py`:
  - Long-poll SQS, parse & validate event, archive raw payload to S3.
  - Idempotent duplicate detection using DynamoDB conditional writes (`attribute_not_exists(event_id)`).
  - Preserve original event record on duplicate; record separate processing attempt & audit entry.
  - Detect delayed events (`ingested_at - event_timestamp > threshold`), out-of-order events (`seq < last_seq`), and missing sequence gaps (`seq > last_seq + 1`).
  - Conditional device state update so older events never overwrite newer device state.
  - Delete SQS message only after durable DynamoDB + S3 operations succeed.
  - Handle worker crashes/retries and DLQ routing.

### Phase 8 — Storage & Notification Services
- Implement `app/services/s3_service.py` (deterministic keys for raw, rejected, failed, benchmark exports) and `app/services/sns_service.py` (alerts for repeated failures, DLQ spikes, sequence/reconciliation anomalies with deduplication/throttling).

### Phase 9 — Frontend Dashboard (APEX EventHub)
- Build responsive Tailwind CSS + Chart.js + vanilla JS dashboard in `templates/index.html` and `static/js/dashboard.js`:
  - Overview KPIs, Event Explorer (search, filter, pagination, payload modal), Device Monitoring (state, missing sequences, history), Performance Monitoring (Chart.js throughput, latency, outcome distribution, queue backlog), Audit & Failure Monitoring (attempts, DLQ, SNS alerts), and safe local Simulation Controls.

### Phase 10 — Complete Local Deployment
- Create `Dockerfile`, `docker-compose.yml` (Moto, infra-init, Flask+Gunicorn, Worker, Nginx), `nginx/nginx.conf`, and `gunicorn.conf.py`.
- Verify local Python deployment end-to-end (Moto + infra-init + Flask/Waitress + Worker + Dashboard).

### Phase 11 — Testing & Benchmarking
- Execute full `pytest` suite (unit + integration + failure recovery).
- Run `locust` progressive load tests (`benchmarks/locustfile.py`), measure P50/P95/P99 latency, throughput, backlog, error rate, duplicate accuracy, and export JSON + Markdown reports.
- Finalize `AWS_DEPLOYMENT_GUIDE.md` and `PROGRESS.md`.
