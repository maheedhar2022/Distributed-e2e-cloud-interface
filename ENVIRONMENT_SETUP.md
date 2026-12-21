# ENVIRONMENT_SETUP.md — APEX EventHub

## 1. Verified Host Environment (Windows)

| Tool | Detected Version / Status | Notes |
| :--- | :--- | :--- |
| **OS** | Windows | PowerShell 5.1 |
| **Python** | `3.11.5` | Used for `.venv` |
| **pip** | `26.1.2` | Package manager |
| **Git** | `2.50.1.windows.1` | Version control |
| **Node.js / npm** | `v24.16.0` / `11.13.0` | Available if needed |
| **Docker / Compose** | `29.1.3` / `v2.40.3-desktop.1` | Installed; daemon stopped during local Python run |
| **AWS CLI** | Not installed | Not required for local Boto3 + Moto execution |

## 2. Local AWS Emulation Choice

- **Selected Emulator:** **Moto Server (`moto[server]`)**
- **Why:** LocalStack's unified Docker image requires a registered `LOCALSTACK_AUTH_TOKEN`. Moto Server is open-source (Apache-2.0), requires no account or token, and emulates SQS (with DLQ & redrive policies), DynamoDB (with conditional writes), S3, and SNS locally on port `5000`.

## 3. Reproducible Setup Steps

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Copy environment configuration
Copy-Item .env.example .env

# 4. Start Moto Server (local AWS emulator)
moto_server -H 127.0.0.1 -p 5000

# 5. Initialize local AWS resources (in another terminal)
python infra/init_aws.py
```
