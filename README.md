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

Starting with python run_local_stack.py saves local account records, including password hashes, in .local/accounts.sqlite3. Keep this private and outside version control. The API restores missing accounts when Moto starts. Devices, events and password reset links remain temporary. Cloud deployments continue to use DynamoDB alone.

## Demonstrating event delivery

- Register a device under Devices. Open Simulator and select the network outage scenario. Buffer several updates, then select Reconnect and send. The browser stores up to 100 synthetic events per account, preserving IDs and timestamps across retries. This is a manual outage demo. Clearing browser storage removes pending events.
- Select an event ID in Home or Events to inspect timestamps and processing attempts. Exports use the filtered portal results (latest 100 stored events) or the selected admin table page. Treat these downloads as private.
- Admin Overview polls queue and outcome counters alongside SQS, DynamoDB and S3 health checks. Counts are snapshots of different stages, not a single batch. Benchmark results display the saved report from benchmarks/results/benchmark_summary.json locally or benchmarks/locust_local_run.json in S3. A missing probe value means that run did not measure it.
- Admin dead-letter inspection reads up to 10 visible messages. SQS receives increase receive counts. Replay revalidates the selected message, sends its original body to the processing queue, records an audit entry and then deletes the original. If a send or audit fails, wait for visibility to return and check the audit log before retrying. Delivery is at least once. Invalid messages remain in the DLQ.
- For cloud use, scope the API role's SQS ReceiveMessage, DeleteMessage and ChangeMessageVisibility permissions to the DLQ, with GetQueueUrl for both queues and SendMessage on the main queue. Allow the report reader to get the benchmark object. Test with the emulator before granting cloud access.
