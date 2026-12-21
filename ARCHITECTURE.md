# ARCHITECTURE.md — APEX EventHub

## 1. System Overview

**APEX EventHub** is a distributed edge-to-cloud asynchronous event ingestion and reconciliation bus designed to reliably ingest, validate, queue, process, reconcile, archive, and monitor IoT sensor telemetry under real-world failure conditions (duplicates, malformed payloads, delays, out-of-order delivery, intermittent connectivity, and worker crashes).

```mermaid
flowchart LR
    Edge["Edge Device Simulators<br/>(Local Buffer + Backoff/Jitter)"] -->|HTTPS/HTTP POST + X-API-Key| API["Flask Ingestion API<br/>(Pydantic Validation)"]
    API -->|Invalid Payload 400/422| S3Rej["S3: rejected/"]
    API -->|Valid Payload| SQS["SQS Standard Queue<br/>(Long Polling + Visibility Timeout)"]
    API -->|202 Accepted| Edge
    SQS -->|Max Receives Exceeded| DLQ["SQS Dead Letter Queue"]
    SQS -->|Poll Batch| Worker["Async Reconciliation Worker"]
    Worker -->|Raw Archive| S3Raw["S3: raw/"]
    Worker -->|Conditional Writes| DDB["DynamoDB Tables<br/>(Events, DeviceState, Attempts, Reconciliations, Audits)"]
    Worker -->|Anomalies / Failures| SNS["SNS Alert Topic"]
    Dashboard["APEX EventHub UI<br/>(Tailwind + Chart.js)"] -->|REST API| API
    API -->|Query State & Metrics| DDB
    API -->|Queue Depth| SQS
    API -->|Reports| S3Raw
```

## 2. Core Architectural Decisions

1. **Asynchronous Decoupling (HTTP 202):** The Flask API validates incoming telemetry against the Pydantic v1.0 schema and immediately enqueues valid events onto SQS before returning `202 Accepted`. Malformed payloads are rejected with `400`/`422` and archived to S3 `rejected/` for auditability.
2. **At-Least-Once Delivery & Idempotency:** SQS Standard Queues guarantee at-least-once delivery. The worker achieves idempotent processing effects by using DynamoDB conditional `PutItem` (`attribute_not_exists(event_id)`) on `apex-events`. Duplicate deliveries never overwrite the original event record; instead, they are logged as `DUPLICATE` in `apex-processing-attempts` and `apex-reconciliations`.
3. **Out-of-Order & Missing Sequence Reconciliation:** Each device maintains a monotonic sequence counter in `apex-device-state`.
   - `seq == last_seq + 1`: `IN_ORDER`
   - `seq > last_seq + 1`: `GAP_DETECTED` (missing sequences `[last_seq + 1 .. seq - 1]` recorded)
   - `seq <= last_seq`: `OUT_OF_ORDER` (device state is NOT overwritten by older sequence numbers via conditional `UpdateItem` `attribute_not_exists(last_sequence) OR last_sequence < :new_seq`)
4. **Delayed Event Detection:** If `(processed_or_ingested_utc - event_timestamp_utc) > DELAY_THRESHOLD_SECONDS`, the event is flagged as `DELAYED` in reconciliation metadata without discarding it.
5. **Local AWS Emulation (Moto Server):** Moto Server (`moto[server]`) emulates SQS, DLQ, DynamoDB, S3, and SNS locally at `http://127.0.0.1:5000` (or `http://moto:5000` in Docker). A strict safeguard in `app/services/aws_clients.py` aborts startup if `APP_ENV=local` without an explicit local `AWS_ENDPOINT_URL` or if non-dummy credentials are detected.
6. **Cloud Readiness:** Switching to real AWS requires only setting `APP_ENV=cloud`, unsetting `AWS_ENDPOINT_URL`, and attaching an EC2 IAM Instance Profile (Boto3 default credential provider chain).

## 3. DynamoDB Data Model

| Table | Primary Key | Purpose |
| :--- | :--- | :--- |
| `apex-events` | `PK: event_id` | Canonical unique event record (conditional insert prevents overwrite) |
| `apex-device-state` | `PK: device_id` | Latest sequence, latest reading, missing sequences, last seen timestamp |
| `apex-processing-attempts` | `PK: event_id`, `SK: attempt_id` | Every worker delivery/processing attempt and status |
| `apex-reconciliations` | `PK: reconciliation_id` | Classification (`PROCESSED`, `DUPLICATE`, `OUT_OF_ORDER`, `DELAYED`, `GAP_DETECTED`, `FAILED`) |
| `apex-audit-logs` | `PK: audit_id` | Structured system & alert audit trail |
