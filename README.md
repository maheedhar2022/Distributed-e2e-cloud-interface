# RelayGrid — Distributed Edge-to-Cloud Asynchronous Event Ingestion & Reconciliation Bus

**RelayGrid** simulates geographically distributed IoT edge devices transmitting sensor telemetry to a centralized, fault-tolerant ingestion and reconciliation platform.

[Deploy a private AWS demo in Mumbai](infra/DEPLOY.md)

## Key Capabilities

- **Versioned Event Contract (`v1.0`) — Dual Validation:** Strict JSON Schema Draft 2020-12 **and** Pydantic v2 validation with UTC timestamp normalization, payload size enforcement (`MAX_EVENT_PAYLOAD_BYTES` / `MAX_CONTENT_LENGTH`), and canonical failure classification (`INVALID_JSON`, `OVERSIZED_PAYLOAD`, `UNSUPPORTED_SCHEMA_VERSION`, `MISSING_FIELD`, `INVALID_TIMESTAMP`, `INVALID_TYPE`, `UNEXPECTED_FIELD`, `INVALID_VALUE_RANGE`).
- **Duplicate handling and recovery:** A conditional DynamoDB insert reserves each event ID in `PROCESSING`. Only an accepted event or its matching retry can write the raw S3 object, using `If-None-Match: *` to preserve the first archive. A DynamoDB transaction commits the final event status, device state, processing attempt and reconciliation result together. A retry resumes an unfinished claim or records a duplicate of a completed event. Alerts and local cache updates run separately after commit.
- **Delayed & Out-of-Order Reconciliation:** Compares event timestamps against ingestion timestamps, classifies delivery against configurable delay threshold (`DELAY_THRESHOLD_SECONDS=30`) and reconciliation window (`RECONCILIATION_WINDOW_SECONDS=300`) as `ON_TIME`, `LATE_WITHIN_WINDOW`, or `EXPIRED_WINDOW` without losing valid data. Detects sequence gaps (`GAP_DETECTED`), prevents older events from overwriting newer device state, tracks gap closures (`GAP_FILLED` / `SEQUENCE_GAP_FILLED`), and uses optimistic concurrency retries on device state updates.
- **Malformed Payload Handling:** Safely rejects invalid JSON, missing fields, incorrect data types, invalid timestamps, unsupported schema versions, unexpected fields, invalid value ranges, and oversized payloads (HTTP `400`/`413`/`422`). Persists rejection metadata in DynamoDB (`relaygrid-audit-logs`), archives rejected payloads to S3, and exposes `/api/v1/rejections`.
- **Alert Delivery & Custom Threshold Rules:** In-portal email (SNS with human-readable `MessageStructure=json` formatting + SMTP) and SSRF-safe webhook notifications, plus a per-user threshold rules engine (up to 25 rules) supporting `temperature_c`, `humidity_pct`, `pressure_hpa`, `battery_pct`, and `delay_seconds` with operators (`gt`, `gte`, `lt`, `lte`, `eq`), severity (`INFO`, `WARNING`, `CRITICAL`), and cooldowns.
- **Local Wi-Fi Device Auto-Discovery:** `simulators/wifi_discovery.py` scans the local network (ARP table / beacon) and syncs discovered devices to the portal using a discovery token for one-click approval or dismissal.
- **Edge Device Simulators:** Multi-device simulation with SQLite offline buffering, exponential backoff + jitter, concurrent duplicate bursts (`concurrent_duplicates`), configurable failure injection percentages (`--duplicate-rate`, `--delay-rate`, `--out-of-order-rate`, `--malformed-rate`), simultaneous failure simulation (`simultaneous`), 10 malformed variants (including raw broken JSON & oversized payloads), and network outage recovery.
- **Asynchronous Ingestion API:** Flask REST API returning `HTTP 202 Accepted` only after durable SQS enqueue, with API-key auth (`X-API-Key`), request IDs, and structured JSON logging.
- **RelayGrid Dashboard:** Real-time monitoring UI with dedicated analytics panels for Duplicate Handling, Delayed & Out-of-Order Handling, and Malformed Payloads, a Rejections tab, device reconciliation status, failure-injection simulation controls, and event detail inspection.
- **Cloud-Ready:** Environment-driven switch between local Moto Server emulation and real AWS (EC2 + IAM Role + CloudWatch).

## Quick Start (Local Python Mode)

```powershell
# 1. Activate .venv and install dependencies
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. Configure environment
Copy-Item .env.example .env

# 3. Start Moto Server (local AWS emulator)
moto_server -H 127.0.0.1 -p 5000

# 4. Initialize SQS, DLQ, DynamoDB, S3, and SNS
python infra/init_aws.py

# 5. Start Flask API & Background Worker (separate terminals)
python run_api.py
python run_worker.py

# 6. Open Dashboard
# http://127.0.0.1:8000
```

Or launch the full local stack in one command:

```powershell
python run_local_stack.py
```

The home page is available at `http://127.0.0.1:8000/`. Create a regular account at `/register`. Administrators can expand **Administrator sign in** on `/login` and enter the `ADMIN_API_KEY` from `.env` (default local value: `relaygrid-admin-key-local`), or create an email/password administrator with `python -m infra.create_admin`. Set a private `ADMIN_API_KEY` and `SECRET_KEY` before using a cloud deployment.

## Edge Simulator Usage

```powershell
# Simultaneous duplicate, delayed, out-of-order, and malformed injection
python simulators/edge_simulator.py --devices 3 --events-per-device 10 --scenario simultaneous --duplicate-rate 0.25 --delay-rate 0.25 --out-of-order-rate 0.2 --malformed-rate 0.2

# Concurrent duplicate burst from multiple simulated edge clients
python simulators/edge_simulator.py --devices 2 --events-per-device 5 --scenario concurrent_duplicates --concurrent-duplicates 4 --workers 4

# Network outage simulation with offline buffer flush
python simulators/edge_simulator.py --scenario network_outage --flush-buffer

# Retry buffered CLI events without generating new traffic
python simulators/edge_simulator.py --flush-only
```

## Key API Endpoints

| Endpoint                                 | Auth                   | Purpose                                                                                                                                                        |
| ---------------------------------------- | ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/v1/health`                     | Public                 | Health check for SQS, DynamoDB, and S3                                                                                                                         |
| `POST /api/v1/events`                    | `X-API-Key`            | Ingest event (dual JSON Schema + Pydantic validation, `202` after SQS enqueue)                                                                                 |
| `POST /api/v1/portal/events/simulate`    | Signed-in device owner | Generate `normal`, `duplicates`, `delayed`, `out_of_order`, or `invalid` events                                                                                |
| `POST /api/v1/portal/events`             | Signed-in device owner | Submit a complete v1 envelope, including a buffered browser event                                                                                              |
| `GET /api/v1/events`                     | Session / Admin        | List events with `outcome` (`PROCESSED`, `DUPLICATE`, `DELAYED`, `OUT_OF_ORDER`, `GAP_DETECTED`, `GAP_FILLED`, `WINDOW_EXPIRED`), `device_id`, and `q` filters |
| `GET /api/v1/events/<event_id>`          | Session / Admin        | Inspect event record, duplicate count, delay metadata, and processing attempts                                                                                 |
| `GET /api/v1/devices`                    | Session / Admin        | List devices with reconciliation status, open gaps, and duplicate/delay/OOO counters                                                                           |
| `GET /api/v1/reconciliations`            | Admin                  | List reconciliation outcomes, event vs ingestion timestamps, window status, and gap events                                                                     |
| `GET /api/v1/rejections`                 | Admin                  | List classified malformed payload rejections (`?failure_class=...`)                                                                                            |
| `GET /api/v1/stats`                      | Admin                  | Real-time summary, latency percentiles, and `duplicates`, `delay_and_ordering`, and `malformed` analytics                                                      |
| `POST /api/v1/simulate`                  | Admin (local only)     | Trigger simulator scenarios with 1-10 devices, 1-25 events/device, configurable failure injection rates, and concurrency                                       |
| `GET /api/v1/simulate/buffer`            | Admin (local only)     | Return remaining server-side simulator buffer event count                                                                                                      |
| `POST /api/v1/simulate/buffer`           | Admin (local only)     | Send `{"action":"flush"}` to retry up to 200 pending events                                                                                                    |
| `GET /api/v1/admin/dead-letters`         | Admin                  | Inspect up to 10 visible DLQ messages                                                                                                                          |
| `POST /api/v1/admin/dead-letters/replay` | Admin                  | Revalidate and replay a selected valid DLQ message to the main queue                                                                                           |
| `GET /api/v1/admin/benchmark-report`     | Admin                  | Fetch saved benchmark summary (local file or S3 `benchmarks/locust_local_run.json`)                                                                            |
| `GET/PATCH /api/v1/portal/alerts/settings` | Session              | Read or update email, webhook, and trigger alert preferences                                                                                                   |
| `POST /api/v1/portal/alerts/sns-subscribe` | Session              | Subscribe the configured email address to SNS alerts                                                                                                           |
| `POST /api/v1/portal/alerts/test`        | Session                | Send a test alert through configured delivery channels                                                                                                         |
| `GET/POST /api/v1/portal/alerts/rules`   | Session                | List or create custom threshold alert rules                                                                                                                    |
| `PATCH/DELETE /api/v1/portal/alerts/rules/<rule_id>` | Session    | Update or delete a custom threshold alert rule                                                                                                                 |
| `POST /api/v1/portal/discovery/token`    | Session                | Generate a discovery token for the local Wi-Fi auto-discovery agent                                                                                            |
| `GET /api/v1/portal/devices/discovered`  | Session                | List discovered local network devices awaiting review                                                                                                          |
| `POST /api/v1/portal/devices/discovered/sync` | Discovery token   | Replace pending devices with the latest snapshot (up to 50). An empty list clears it. Pending entries expire after 5 minutes.                                                                                              |
| `POST /api/v1/portal/devices/discovered/<fingerprint>/approve` | Session | Approve a discovered device and register it to the account                                                                                                   |
| `DELETE /api/v1/portal/devices/discovered/<fingerprint>` | Session | Dismiss a discovered device from the pending list                                                                                                              |

## Configuration

Additional environment variables (see `.env.example`):

- `DELAY_THRESHOLD_SECONDS` (default: `30`) — threshold after which events are flagged `DELAYED`
- `RECONCILIATION_WINDOW_SECONDS` (default: `300`) — window distinguishing `LATE_WITHIN_WINDOW` from `EXPIRED_WINDOW` (events outside the window are still persisted without data loss)
- `MAX_EVENT_PAYLOAD_BYTES` (default: `65536`) — per-event JSON payload cap classified as `OVERSIZED_PAYLOAD` (`HTTP 413`)
- `MAX_CONTENT_LENGTH` (default: `1048576`) — Flask HTTP request size cap (`HTTP 413`, logged and audited)

## Demonstrating Event Delivery

- Register a device under **Devices**. Open **Simulator** in the signed-in portal, select the network outage scenario, buffer several updates, then select **Reconnect and send**. The browser stores up to 100 synthetic events per account, preserving IDs and timestamps across retries (clearing browser storage removes pending events).
- Example portal request using your own registered device ID and session cookie:

```json
{
  "device_id": "dev-example",
  "scenario": "delayed",
  "delay_seconds": 90,
  "payload": { "temperature_c": 23.5, "humidity_pct": 51, "battery_pct": 83 }
}
```

- The delayed scenario accepts `1-86400` seconds. A delay must exceed `DELAY_THRESHOLD_SECONDS` to receive the delayed flag. Invalid test data deliberately returns `422`.
- Select an event ID in Home or Events to inspect timestamps and processing attempts. Exports use the filtered portal results (latest 100 stored events) or the selected admin table page. Treat these downloads as private.
- Admin Overview polls queue and outcome counters alongside SQS, DynamoDB, and S3 health checks. Benchmark results display the saved report from `benchmarks/results/benchmark_summary.json` locally or `benchmarks/locust_local_run.json` in S3.
- Admin dead-letter inspection reads up to 10 visible messages (SQS receives increase receive counts). Replay revalidates the selected message, sends its original body to the processing queue, records an audit entry, and then deletes the original. Invalid messages remain in the DLQ.
- Browser, admin, and CLI buffers are separate. The admin outage demo buffers alternating messages in `.local/admin-simulator.db`. The CLI uses `simulators/buffers/edge_buffer.db` by default (`--flush-only` retries without generating additional traffic).
- For cloud use, scope the API role's SQS `ReceiveMessage`, `DeleteMessage`, and `ChangeMessageVisibility` permissions to the DLQ, with `GetQueueUrl` for both queues and `SendMessage` on the main queue. Allow the report reader to get the benchmark object.

Browser, admin and CLI buffers are separate. The admin outage demo buffers alternating messages in .local/admin-simulator.db. The CLI uses simulators/buffers/edge_buffer.db by default. Use `python simulators/edge_simulator.py --flush-only` to retry that buffer without generating additional traffic. A connection or authorization failure pauses replay and retains pending IDs. Schema rejections are counted and removed.

## Connecting a registered device over the internet

In the portal open Devices, register one device and keep its one-time key private.
On the producer computer set RELAYGRID_API_URL to the HTTPS ingestion address displayed
by the deployed portal, RELAYGRID_DEVICE_ID to the registered ID, and RELAYGRID_EDGE_API_KEY
to its private key. Use environment variables in the producer process. Do not
commit the key. A local server address only works on the same computer.

Run these commands from the project directory with the virtual environment active.

```bash
python simulators/edge_simulator.py --check
python simulators/edge_simulator.py --scenario normal --events-per-device 5 --rate 1
python simulators/edge_simulator.py --flush-only
```

The client sends POST /api/v1/edge/check with X-API-Key and a JSON device_id.
This verifies active registration and reports the last processed sequence without
sending telemetry. Start one producer per device. The starting sequence reflects
processed events only. Flush any pending events and allow the queue to drain
before starting another run for that device. The check requires connectivity.

The client reuses HTTP connections, does not follow redirects and requires HTTPS
outside loopback. It retries transient failures with the same event ID, using a
3-second connection timeout and 5-second read timeout. Long Retry-After hints
defer delivery to SQLite for later manual replay. Registered and remote clients
use separate default buffer files per URL and device. When upgrading an older CLI
use --buffer-db to explicitly select an existing buffer for its original destination.

The signed-in portal uses GET /api/v1/portal/ping. Click the status button to
remeasure round-trip time. This checks access to the API, not processing latency
or the state of every AWS service. No inbound network ports are opened by this change.

## Improvement Roadmap

See [PROJECT_IMPROVEMENT_ROADMAP.md](PROJECT_IMPROVEMENT_ROADMAP.md) for prioritized recommendations covering authentication, device credentials, AWS architecture, failure recovery, benchmarking, and user experience.

See [DEPLOYMENT_RUNBOOK.md](DEPLOYMENT_RUNBOOK.md) for the recommended EC2, HTTPS, IAM, SQS, DynamoDB, S3 and SNS deployment path and its readiness checklist.

## Testing & Benchmarks

```powershell
# Run automated unit and integration tests
pytest -v

# Run frontend simulator buffer & preview tests
node --test tests/simulator.test.js

# Run local end-to-end benchmark (worker outage recovery, simultaneous chaos, concurrent duplicates, Locust)
python benchmarks/run_local_e2e_benchmark.py
```

Latest benchmark output is saved to `benchmarks/results/benchmark_summary.json` and exported to S3 under `benchmarks/`.

## Local Accounts

Starting with `python run_local_stack.py` saves local account records, including password hashes, in `.local/accounts.sqlite3`. Keep this private and outside version control. The API restores missing accounts and registered devices (including their credential hashes, status, and last sequence) when Moto starts. Keep the same checkout and SQLite file. Event history, unowned simulator devices, and password reset links remain temporary. Cloud deployments continue to use DynamoDB alone.

## Contributors

Thanks to everyone who has contributed to **RelayGrid**:

| Contributor             | GitHub                                                       | Recent Contributions                                                                                                                                    |
| ----------------------- | ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Maheedhar Panguluri** | [@maheedhar2022](https://github.com/maheedhar2022)           | Alert delivery (SNS/SMTP + SSRF-safe webhooks), threshold alert rules engine, human-readable SNS email formatting, Wi-Fi device auto-discovery, EC2 template hardening, deployment runbook, notification/device key rotation |
| **Purajit Mahapatra**   | [@purajitmahapatra92](https://github.com/purajitmahapatra92) | RelayGrid rebrand, private EC2 demo CloudFormation stack & systemd services, OpenWeather integration, dashboard & API fixes, simulator/portal updates |
| **Dushyanth**           | [@GitbyDushyanth](https://github.com/GitbyDushyanth)         | Repository maintenance and pull request reviews/merges                                                                                                  |

<a href="https://github.com/maheedhar2022/Distributed-e2e-cloud-interface/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=maheedhar2022/Distributed-e2e-cloud-interface" alt="Contributors" />
</a>

## GitHub Star Tracker

![GitHub Repo stars](https://img.shields.io/github/stars/maheedhar2022/Distributed-e2e-cloud-interface?style=for-the-badge&logo=github)
![GitHub forks](https://img.shields.io/github/forks/maheedhar2022/Distributed-e2e-cloud-interface?style=for-the-badge&logo=github)

<a href="https://star-history.com/#maheedhar2022/Distributed-e2e-cloud-interface&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=maheedhar2022/Distributed-e2e-cloud-interface&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=maheedhar2022/Distributed-e2e-cloud-interface&type=Date" />
    <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=maheedhar2022/Distributed-e2e-cloud-interface&type=Date" />
  </picture>
</a>

## Live weather API

1. Obtain a Current Weather Data key from https://home.openweathermap.org/api_keys.
2. From the project root with the Python environment activated, run `python configure_weather.py`.
   Paste the provider key into the hidden prompt on your own computer. This updates
   OPENWEATHER_API_KEY in the ignored .env file. For hosted deployments inject that
   variable into Flask instead. A device key cannot substitute for this key.
3. Restart the API. Sign in as a portal user, register a dedicated active device,
   then open Weather and fetch a city such as Hyderabad,IN. Select the device and
   click Send to RelayGrid to queue the observation.
4. Check Events for the OpenWeather source. The observed time comes from the
   provider and can trigger delayed-event classification.

POST /api/v1/portal/weather/preview accepts a city. POST /api/v1/portal/weather/import
takes the same city, the preview observation_id and an owned device_id. Both require
a signed-in session. The server sends the city to OpenWeather and validates the
temperature, pressure and humidity before enqueueing. No background API polling is
enabled. The provider key is shared by portal users. Each API process caches results
for ten minutes per city and permits one new provider call per five seconds. Check
your provider quota before enabling this for public users. Use a dedicated device
per location and let its previous update process before importing another.
