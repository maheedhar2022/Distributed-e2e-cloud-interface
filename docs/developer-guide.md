# RelayGrid developer guide

[Start the local demo](../README.md#try-it-on-windows) first. For the commands below, open another PowerShell window in the project folder and activate the virtual environment with `.\.venv\Scripts\Activate.ps1`.

## Send one reading with Java

For a sensor computer with JDK 17 or newer, copy just [RelayEdge.java](../simulators/RelayEdge.java). No Python installation or Java libraries are needed on that computer. The server must include the updated device check endpoint.

Register a test sensor under **Devices**. From the folder containing the Java file, replace the device ID below with yours. For a remote server, replace the local URL with your trusted HTTPS ingestion URL.

```powershell
$env:RELAYGRID_DEVICE_ID = "dev-your-id"
$env:RELAYGRID_API_URL = "http://127.0.0.1:8000/api/v1/events"
java RelayEdge.java --check
java RelayEdge.java 4.2
```

Enter the device key at the hidden prompt. For automation, supply it through `RELAYGRID_EDGE_API_KEY` from a secret store. The client rejects redirects and allows plain HTTP only on 127.0.0.1 or [::1].

The first command verifies access without sending data. The second queues a 4.2 °C reading. Use one sender per device and wait for **Events** to show the processed reading before sending another. The client uses the last processed sequence and creates a new event ID each run. Check **Events** before retrying an uncertain delivery. Use the Python simulator below for offline buffering or bursts.

## Connect a registered device

In **Devices**, register a device and save its one-time key privately. Set these environment variables on the computer that sends updates.

| Variable | Value |
| --- | --- |
| `RELAYGRID_API_URL` | The ingestion URL shown in Devices. Use HTTPS for remote connections. |
| `RELAYGRID_DEVICE_ID` | The registered device ID |
| `RELAYGRID_EDGE_API_KEY` | The device's private key |

```powershell
python simulators/edge_simulator.py --check
python simulators/edge_simulator.py --scenario normal --events-per-device 5 --rate 1
python simulators/edge_simulator.py --flush-only
```

The first command checks the connection without sending a reading. The second sends five readings. The third retries buffered readings without generating new ones. Run one producer per device and let pending events finish before starting another run.

The browser, admin simulator and command-line client each keep their own pending updates. The browser holds up to 100 per account. Clearing browser storage removes them.

## Import live weather

1. Get an [OpenWeather API key](https://home.openweathermap.org/api_keys). Run `python configure_weather.py` and enter the key at the hidden prompt. The script updates `OPENWEATHER_API_KEY` in your local `.env`.
2. Restart the app. Register a device for the location, then open **Weather** and search for a city such as `Hyderabad,IN`.
3. Select the device, click **Send to RelayGrid**, and check **Events**. An older observation may be marked as delayed.

Weather imports are manual. Portal users share the server's provider quota. Keep the provider key and device keys private.

## Simulator scenarios

Use a fresh terminal with the virtual environment active and no remote device variables set. These examples target the local demo.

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

## API reference

The portal uses a signed-in session. Administrators can use **Administrator sign in** on the login page with the local `ADMIN_API_KEY` or create an administrator with `python -m infra.create_admin`. Replace the development secrets before deploying.

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `GET /api/v1/health` | Public | Check that the API responds |
| `GET /api/v1/admin/health` | Admin | Check SQS, DynamoDB, S3 and the release revision when available |
| `POST /api/v1/events` | `X-API-Key` | Ingest event (dual JSON Schema + Pydantic validation, `202` after SQS enqueue) |
| `POST /api/v1/portal/events/simulate` | Signed-in device owner | Generate `normal`, `duplicates`, `delayed`, `out_of_order`, or `invalid` events |
| `POST /api/v1/portal/events` | Signed-in device owner | Submit a complete v1 envelope, including a buffered browser event |
| `GET /api/v1/events` | Session / Admin | List events with `outcome` (`PROCESSED`, `DUPLICATE`, `DELAYED`, `OUT_OF_ORDER`, `GAP_DETECTED`, `GAP_FILLED`, `WINDOW_EXPIRED`), `device_id`, and `q` filters |
| `GET /api/v1/events/<event_id>` | Session / Admin | Inspect event record, duplicate count, delay metadata, and processing attempts |
| `GET /api/v1/devices` | Session / Admin | List devices with reconciliation status, open gaps, and duplicate/delay/OOO counters |
| `GET /api/v1/reconciliations` | Admin | List reconciliation outcomes, event vs ingestion timestamps, window status, and gap events |
| `GET /api/v1/rejections` | Admin | List classified malformed payload rejections (`?failure_class=...`) |
| `GET /api/v1/stats` | Admin | Real-time summary, latency percentiles, and `duplicates`, `delay_and_ordering`, and `malformed` analytics |
| `POST /api/v1/simulate` | Admin (local only) | Trigger simulator scenarios with 1-10 devices, 1-25 events/device, configurable failure injection rates, and concurrency |
| `GET /api/v1/simulate/buffer` | Admin (local only) | Return remaining server-side simulator buffer event count |
| `POST /api/v1/simulate/buffer` | Admin (local only) | Send `{"action":"flush"}` to retry up to 200 pending events |
| `GET /api/v1/admin/dead-letters` | Admin | Inspect up to 10 visible DLQ messages |
| `POST /api/v1/admin/dead-letters/replay` | Admin | Revalidate and replay a selected valid DLQ message to the main queue |
| `GET /api/v1/admin/benchmark-report` | Admin | Fetch saved benchmark summary (local file or S3 `benchmarks/locust_local_run.json`) |
| `GET/PATCH /api/v1/portal/alerts/settings` | Session | Read or update email, webhook, and trigger alert preferences |
| `POST /api/v1/portal/alerts/sns-subscribe` | Session | Subscribe the configured email address to SNS alerts |
| `POST /api/v1/portal/alerts/test` | Session | Send a test alert through configured delivery channels |
| `GET/POST /api/v1/portal/alerts/rules` | Session | List or create custom threshold alert rules |
| `PATCH/DELETE /api/v1/portal/alerts/rules/<rule_id>` | Session | Update or delete a custom threshold alert rule |
| `POST /api/v1/portal/discovery/token` | Session | Generate a discovery token for the local Wi-Fi auto-discovery agent |
| `GET /api/v1/portal/devices/discovered` | Session | List discovered local network devices awaiting review |
| `POST /api/v1/portal/devices/discovered/sync` | Discovery token | Replace pending devices with the latest snapshot (up to 50). An empty list clears it. Pending entries expire after 5 minutes. |
| `POST /api/v1/portal/devices/discovered/<fingerprint>/approve` | Session | Approve a discovered device and register it to the account |
| `DELETE /api/v1/portal/devices/discovered/<fingerprint>` | Session | Dismiss a discovered device from the pending list |

## Configuration

See [the environment template](../.env.example) for the full list of settings.

- `DELAY_THRESHOLD_SECONDS` (default: `30`) — threshold after which events are flagged `DELAYED`
- `RECONCILIATION_WINDOW_SECONDS` (default: `300`) — window distinguishing `LATE_WITHIN_WINDOW` from `EXPIRED_WINDOW` (events outside the window are still persisted without data loss)
- `MAX_EVENT_PAYLOAD_BYTES` (default: `65536`) — per-event JSON payload cap classified as `OVERSIZED_PAYLOAD` (`HTTP 413`)
- `MAX_CONTENT_LENGTH` (default: `1048576`) — Flask HTTP request size cap (`HTTP 413`, logged and audited)

## Tests and benchmarks

Run the Python tests and both browser test files from the project root. The browser tests require Node.js.

```powershell
python -m pytest -q
node --test tests/simulator.test.js tests/portal-discovery.test.js
```

Stop the local demo before starting the benchmark so it can use ports 5000 and 8000. Run `python benchmarks/run_local_e2e_benchmark.py`. Read the results in `benchmarks/results/benchmark_summary.json`.

## Local data

Starting with `python run_local_stack.py` saves local account records, including password hashes, in `.local/accounts.sqlite3`. Keep this private and outside version control. The API restores missing accounts and registered devices (including their credential hashes, status, and last sequence) when Moto starts. Keep the same checkout and SQLite file. Event history, unowned simulator devices, and password reset links remain temporary. Cloud deployments continue to use DynamoDB alone.
