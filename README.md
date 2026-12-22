# APEX EventHub — Distributed Edge-to-Cloud Asynchronous Event Ingestion & Reconciliation Bus

**APEX EventHub** simulates geographically distributed IoT edge devices transmitting sensor telemetry to a centralized, fault-tolerant ingestion and reconciliation platform.

## Key Capabilities

- **Versioned Event Contract (`v1.0`):** Strict Pydantic validation with UTC timestamps, device IDs, sequence numbers, and typed sensor payloads.
- **Edge Device Simulators:** Multi-device simulation with persistent local buffering, exponential backoff + jitter, duplicate injection, malformed payloads, delayed delivery, out-of-order sequences, and network outage recovery.
- **Asynchronous Ingestion API:** Flask REST API returning `HTTP 202 Accepted` only after durable SQS enqueue, with API-key auth (`X-API-Key`), request IDs, and structured JSON logging.
- **Reconciliation Engine:** Background SQS worker performing idempotent DynamoDB conditional writes, out-of-order protection, sequence gap detection, delayed event tagging, DLQ redrive handling, S3 archival, and throttled SNS alerting.
- **APEX EventHub Dashboard:** Real-time monitoring UI built with Tailwind CSS, Chart.js, and vanilla JavaScript.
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

The home page is available at `http://127.0.0.1:8000/`. Create a regular account at `/register`. Administrators can expand **Administrator sign in** on `/login` and enter the `ADMIN_API_KEY` from `.env` (default local value: `apex-admin-key-local`), or create an email/password administrator with `python -m infra.create_admin`. Set a private `ADMIN_API_KEY` and `SECRET_KEY` before using a cloud deployment.

## Documentation

- [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)
- [ARCHITECTURE.md](ARCHITECTURE.md)
- [REQUIREMENTS_TRACEABILITY.md](REQUIREMENTS_TRACEABILITY.md)
- [ENVIRONMENT_SETUP.md](ENVIRONMENT_SETUP.md)
- [AWS_DEPLOYMENT_GUIDE.md](AWS_DEPLOYMENT_GUIDE.md)
- [PROGRESS.md](PROGRESS.md)

## Local accounts

Starting with python run_local_stack.py saves local account records, including password hashes, in .local/accounts.sqlite3. Keep this private and outside version control. The API restores missing accounts and registered devices, including their credential hashes, status and last sequence, when Moto starts. Keep the same checkout and SQLite file. Event history, unowned simulator devices and password reset links remain temporary. Cloud deployments continue to use DynamoDB alone.

## Demonstrating event delivery

- Register a device under Devices. Open Simulator and select the network outage scenario. Buffer several updates, then select Reconnect and send. The browser stores up to 100 synthetic events per account, preserving IDs and timestamps across retries. This is a manual outage demo. Clearing browser storage removes pending events.
- Select an event ID in Home or Events to inspect timestamps and processing attempts. Exports use the filtered portal results (latest 100 stored events) or the selected admin table page. Treat these downloads as private.
- Admin Overview polls queue and outcome counters alongside SQS, DynamoDB and S3 health checks. Counts are snapshots of different stages, not a single batch. Benchmark results display the saved report from benchmarks/results/benchmark_summary.json locally or benchmarks/locust_local_run.json in S3. A missing probe value means that run did not measure it.
- Admin dead-letter inspection reads up to 10 visible messages. SQS receives increase receive counts. Replay revalidates the selected message, sends its original body to the processing queue, records an audit entry and then deletes the original. If a send or audit fails, wait for visibility to return and check the audit log before retrying. Delivery is at least once. Invalid messages remain in the DLQ.
- For cloud use, scope the API role's SQS ReceiveMessage, DeleteMessage and ChangeMessageVisibility permissions to the DLQ, with GetQueueUrl for both queues and SendMessage on the main queue. Allow the report reader to get the benchmark object. Test with the emulator before granting cloud access.

## Simulator and API quick reference

Use Simulator in the signed-in portal. Select an active device, adjust temperature, humidity or battery, and check the live JSON preview. A 202 response means SQS accepted the submission. Use **Find in Events** to see the worker outcome after processing. The event list displays the most recent 100 stored updates. Duplicate deliveries share an ID. Out-of-order tests send two distinct IDs, with the higher sequence sent first. SQS may reorder them.

| Method and path | Access | Behavior |
| --- | --- | --- |
| POST /api/v1/portal/events/simulate | Signed-in device owner | Generate normal, duplicates, delayed, out_of_order or invalid events |
| POST /api/v1/portal/events | Signed-in device owner | Submit a complete v1 envelope, including a buffered browser event |
| POST /api/v1/events | Edge device key in X-API-Key | Ingest a complete v1 envelope from an edge script |
| POST /api/v1/simulate | Local admin | Run a batch with 1-10 devices and 1-25 base events per device |
| GET /api/v1/simulate/buffer | Local admin | Return remaining server-side event count |
| POST /api/v1/simulate/buffer | Local admin | Send {"action":"flush"} to retry up to 200 pending events |

Example portal request using your own registered device ID and session cookie

```json
{"device_id":"dev-example","scenario":"delayed","delay_seconds":90,"payload":{"temperature_c":23.5,"humidity_pct":51,"battery_pct":83}}
```

The delayed scenario accepts 1-86400 seconds. A delay must exceed DELAY_THRESHOLD_SECONDS to receive the delayed flag. Invalid test data deliberately returns 422.

Browser, admin and CLI buffers are separate. The admin outage demo buffers alternating messages in .local/admin-simulator.db. The CLI uses simulators/buffers/edge_buffer.db by default. Use `python simulators/edge_simulator.py --flush-only` to retry that buffer without generating additional traffic. A connection or authorization failure pauses replay and retains pending IDs. Schema rejections are counted and removed.

## Connecting a registered device over the internet

In the portal open Devices, register one device and keep its one-time key private.
On the producer computer set APEX_API_URL to the HTTPS ingestion address displayed
by the deployed portal, APEX_DEVICE_ID to the registered ID, and APEX_EDGE_API_KEY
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
