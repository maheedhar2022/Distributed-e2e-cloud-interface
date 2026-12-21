# REQUIREMENTS_TRACEABILITY.md — APEX EventHub

| Req ID | Requirement Summary | Phase | Target Component / File(s) | Verification Method | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| REQ-01 | Environment inspection & reproducible setup guide | 1 | `ENVIRONMENT_SETUP.md`, `.venv` | CLI tool checks & pip verify | Done |
| REQ-02 | Modular repo structure & Flask app factory | 2 | `app/__init__.py`, `app/config.py`, `README.md` | Import & `pytest` | Done |
| REQ-03 | Versioned Pydantic event contract (UTC, types, metadata) | 3 | `app/schemas/events.py` | `tests/test_schemas.py` (9 passed) | Done |
| REQ-04 | Edge simulators (duplicates, malformed, delayed, out-of-order, offline buffer, backoff+jitter) | 4 | `simulators/edge_simulator.py` | `tests/test_simulator.py` (2 passed) + live run | Done |
| REQ-05 | Flask REST API (202 on SQS enqueue, API-key auth, logging, request IDs) | 5 | `app/routes/api.py`, `app/auth/api_key.py` | `tests/test_api.py` (5 passed) | Done |
| REQ-06 | Local AWS infra (SQS+DLQ, DynamoDB, S3, SNS) via Boto3 + local safeguards | 6 | `infra/init_aws.py`, `app/services/aws_clients.py` | `infra/init_aws.py` + `tests/conftest.py` | Done |
| REQ-07 | Async reconciliation worker (idempotency, out-of-order, gaps, DLQ, crash recovery) | 7 | `app/worker/processor.py`, `app/reconciliation/engine.py` | `tests/test_worker_reconciliation.py` (5 passed) | Done |
| REQ-08 | S3 archival & SNS alerting with deduplication/throttling | 8 | `app/services/s3_service.py`, `app/services/sns_service.py` | `test_api.py` + `test_worker_reconciliation.py` | Done |
| REQ-09 | APEX EventHub dashboard (Tailwind, Chart.js, vanilla JS, live metrics) | 9 | `templates/index.html`, `static/js/dashboard.js` | Live HTTP 200 + API integration | Done |
| REQ-10 | Docker, Compose, Gunicorn, Nginx deployment configuration | 10 | `Dockerfile`, `docker-compose.yml`, `nginx/nginx.conf`, `gunicorn.conf.py` | Config authored; local Python runtime verified | Done |
| REQ-11 | Automated Pytest suite & Locust load benchmarks | 11 | `tests/`, `benchmarks/locustfile.py`, `benchmarks/BENCHMARK_REPORT.md` | 21/21 `pytest` passed + Locust 92 reqs (0% fail) | Done |
| REQ-12 | Cloud readiness & EC2 migration guide (no real AWS calls) | 11 | `AWS_DEPLOYMENT_GUIDE.md` | Documentation & safety guard verified | Done |
