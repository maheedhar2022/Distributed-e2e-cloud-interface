# BENCHMARK_REPORT.md — APEX EventHub

**Generated:** 2026-12-21T05:48:09Z  
**Environment:** Local Windows (Python 3.11.5) + Waitress WSGI + Single-Process Moto Server (`127.0.0.1:5000`)  
**Machine-Readable Artifacts:**
- [benchmark_summary.json](benchmarks/results/benchmark_summary.json)
- [locust_run_stats.csv](benchmarks/results/locust_run_stats.csv)
- S3 Archive: `s3://apex-eventhub-archive/benchmarks/locust_local_run.json`

> **Emulator Disclaimer:** These measurements reflect local in-memory Moto Server emulation on a single Windows host, where Moto serializes HTTP requests for SQS, DynamoDB, S3, and SNS in one Python process. Real AWS managed services (SQS + DynamoDB + S3) exhibit substantially different concurrency and tail-latency characteristics.

---

## 1. Test Workload

1. **Edge Simulator (`mixed` scenario):** 3 devices × 10 events (`35` total generated: `31` accepted with `202`, `4` malformed rejected with `422`).
2. **Locust Load Test:** `10` concurrent `EdgeDeviceUser`s, spawn rate `5/s`, `10s` duration (`70%` valid, `20%` duplicate, `10%` delayed).

## 2. HTTP Ingestion Performance (Locust)

| Endpoint | Requests | Failures | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) | Throughput (req/s) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `POST /api/v1/events [valid]` | 68 | 0 (0.00%) | 744.8 | 750 | 970 | 1500 | 7.91 |
| `POST /api/v1/events [duplicate]` | 15 | 0 (0.00%) | 803.2 | 750 | 1200 | 1200 | 1.75 |
| `POST /api/v1/events [delayed]` | 9 | 0 (0.00%) | 575.2 | 680 | 800 | 800 | 1.05 |
| **Aggregated** | **92** | **0 (0.00%)** | **737.8** | **750** | **1000** | **1500** | **10.71** |

## 3. End-to-End Reconciliation & Processing Outcomes

- **Total Received:** `117` (`98` unique events stored + `16` duplicate deliveries + `4` malformed rejected; note: `delayed` and `out_of_order` are anomaly classifications on processed events)
- **Processed In-Order:** `78`
- **Duplicates Blocked (Idempotent):** `16`
- **Malformed Rejected (422 + S3 `rejected/`):** `4`
- **Delayed Events Flagged:** `14`
- **Out-of-Order Events Flagged:** `5`
- **Sequence Gaps Detected:** `8`
- **Processing Failures / DLQ:** `0` / `0`
- **Active Devices:** `13`
- **End-to-End Processing Latency (Ingest → Worker Commit):** Avg `17,100.57 ms`, P50 `16,841.03 ms`, P95 `32,071.44 ms`, P99 `33,934.85 ms` (queue backlog `5` at 15s drain cutoff).
