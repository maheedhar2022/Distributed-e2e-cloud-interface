# RelayGrid

RelayGrid helps you track updates from devices when the internet is unreliable. You can see which readings arrived, which went missing, and whether a device sent the same reading twice.

For example, a delivery truck sends a temperature reading every minute. If reading 43 arrives before reading 42, RelayGrid flags the gap. When 42 arrives, it fills the gap without replacing the newer reading. If the truck sends 42 again, RelayGrid records the retry and counts the reading only once.

## Try it on Windows

You can run the demo without an AWS account or physical devices. Install Python 3.11, then open PowerShell in the project folder.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe run_local_stack.py
```

Keep PowerShell open and visit [RelayGrid on your computer](http://127.0.0.1:8000/).

### Simulate a connection outage

1. Create an account and sign in. In **Devices**, add a device named `Truck sensor`.
2. Open **Simulator**, select your device, and choose **Network outage and reconnect**.
3. Click **Buffer update locally** twice. The browser holds both readings until you click **Reconnect and send**.
4. Open **Events** and select a reading to see when it arrived and how RelayGrid processed it.

Press **Ctrl+C** in PowerShell to stop the demo. To restart, run the last command again. Local accounts and registered devices survive a restart. Local event history is temporary.

## How it works

The Python API checks each update and places it in an Amazon SQS queue. A background worker checks for duplicates and missing readings, saves the original update in Amazon S3, and records the result in DynamoDB. The local demo uses Moto to simulate these AWS services.

## More guides

- [Connect a device, import live weather, or use the API](docs/developer-guide.md)
- [Run tests and benchmarks](docs/developer-guide.md#tests-and-benchmarks)
- [Deploy a private demo on EC2](infra/DEPLOY.md)
- [Plan a public AWS deployment](DEPLOYMENT_RUNBOOK.md)

## Contributors

[Maheedhar Panguluri](https://github.com/maheedhar2022) &middot; [Purajit Mahapatra](https://github.com/purajitmahapatra92) &middot; [Dushyanth](https://github.com/GitbyDushyanth)
