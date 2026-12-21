# API_DOCS.md — APEX EventHub REST API

Base URL (Local): `http://127.0.0.1:8000`

## Authentication
- **Edge Ingestion (`POST /api/v1/events`):** Requires `X-API-Key` header matching `EDGE_API_KEYS`.
- **Dashboard Read Endpoints:** Same-origin GET endpoints; no secrets exposed in frontend code.
- **Local Simulation (`POST /api/v1/simulate`):** Restricted to `APP_ENV=local` (`403` in cloud mode).

## Endpoints

| Method | Path | Description | Status Codes |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/health` | Checks SQS, DynamoDB, and S3 connectivity | `200`, `503` |
| `POST` | `/api/v1/events` | Validates event against Pydantic `v1.0` contract and enqueues to SQS | `202`, `400`, `401`, `413`, `422` |
| `GET` | `/api/v1/events` | Paginated event explorer (`device_id`, `outcome`, `q`, `page`, `page_size`) | `200` |
| `GET` | `/api/v1/events/<event_id>` | Event detail + DynamoDB processing attempt history | `200`, `404` |
| `GET` | `/api/v1/devices` | All tracked device states | `200` |
| `GET` | `/api/v1/devices/<device_id>` | Single device state + recent event history | `200`, `404` |
| `GET` | `/api/v1/stats` | Aggregated KPIs, latency percentiles (P50/P95/P99), time series, outcome counts | `200` |
| `GET` | `/api/v1/reconciliations` | Recent reconciliation outcomes (`limit`) | `200` |
| `GET` | `/api/v1/queues` | SQS main queue, DLQ, and SNS alert inbox metrics + recent alerts | `200` |
| `GET` | `/api/v1/audit-logs` | Audit trail and processing attempts | `200` |
| `GET` | `/api/v1/benchmarks` | Lists exported benchmark reports in S3 `benchmarks/` | `200` |
| `POST` | `/api/v1/simulate` | Local-only simulation trigger (`scenario`, `devices`, `events_per_device`) | `200`, `403` |
