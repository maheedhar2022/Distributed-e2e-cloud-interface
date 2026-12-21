# AWS_DEPLOYMENT_GUIDE.md — APEX EventHub

> **Note:** This guide documents the planned migration from local Moto Server emulation to real AWS services. **Do not execute these steps until cloud deployment is explicitly approved.**

## 1. Local-to-Cloud Configuration Switch

APEX EventHub separates local and cloud configuration purely via environment variables:

| Variable | Local Mode (`Moto`) | Cloud Mode (`AWS EC2`) |
| :--- | :--- | :--- |
| `APP_ENV` | `local` | `cloud` |
| `AWS_ENDPOINT_URL` | `http://127.0.0.1:5000` (or `http://moto:5000`) | *(unset / empty)* |
| `AWS_ACCESS_KEY_ID` | `test` | *(unset — uses EC2 IAM Instance Profile)* |
| `AWS_SECRET_ACCESS_KEY` | `test` | *(unset — uses EC2 IAM Instance Profile)* |
| `AWS_REGION` | `us-east-1` | Target AWS Region (e.g., `us-east-1`) |

`Settings.validate_safety()` enforces that dummy credentials (`test`) are rejected when `APP_ENV=cloud`.

## 2. Target AWS Resources

1. **Amazon SQS**:
   - `apex-events-dlq` (14-day retention)
   - `apex-events-queue` (`VisibilityTimeout=30s`, `ReceiveMessageWaitTimeSeconds=10`, `RedrivePolicy maxReceiveCount=3`)
2. **Amazon DynamoDB** (`PAY_PER_REQUEST` / On-Demand):
   - `apex-events`, `apex-device-state`, `apex-processing-attempts`, `apex-reconciliations`, `apex-audit-logs`
3. **Amazon S3**:
   - `apex-eventhub-archive` (with SSE-S3 encryption, block public access, and lifecycle policy to Glacier after 90 days)
4. **Amazon SNS**:
   - `apex-eventhub-alerts` (Email / Slack / PagerDuty HTTPS subscription)
5. **Amazon EC2 + Nginx + Gunicorn**:
   - `t3.small` or `t3.medium` Ubuntu 22.04/24.04 instance running Docker Compose (API + Worker + Nginx)

## 3. Minimum IAM Instance Profile Policy (Least Privilege)

Attach an IAM Role to the EC2 instance with permissions scoped strictly to the project's resources:
- `sqs:SendMessage`, `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:GetQueueUrl`, `sqs:GetQueueAttributes` on `apex-events-*`
- `dynamodb:PutItem`, `dynamodb:GetItem`, `dynamodb:UpdateItem`, `dynamodb:Query`, `dynamodb:Scan`, `dynamodb:DescribeTable` on `arn:aws:dynamodb:*:*:table/apex-*`
- `s3:PutObject`, `s3:GetObject`, `s3:ListBucket`, `s3:HeadBucket` on `arn:aws:s3:::apex-eventhub-archive*`
- `sns:Publish`, `sns:CreateTopic` on `arn:aws:sns:*:*:apex-eventhub-alerts`
- `logs:CreateLogGroup`, `logs:CreateLogStream`, `logs:PutLogEvents` for CloudWatch Logs

## 4. Security Group & HTTPS Requirements

- **Inbound:**
  - `443/tcp` (HTTPS via ACM + ALB or Nginx + Certbot/Let's Encrypt) from Edge Device CIDRs / `0.0.0.0/0`
  - `22/tcp` (SSH) restricted to administrator IP only
  - Block direct access to port `8000` (Gunicorn) and `5000` externally
- **Outbound:** `443/tcp` to AWS regional endpoints (or VPC Gateway/Interface Endpoints for S3, DynamoDB, SQS, SNS).

## 5. CloudWatch Monitoring

- Forward structured JSON logs from Gunicorn and `run_worker.py` to **CloudWatch Logs** via the CloudWatch Agent or Docker `awslogs` driver.
- Create CloudWatch Alarms on:
  - `ApproximateNumberOfMessagesVisible > 0` on `apex-events-dlq`
  - `ApproximateAgeOfOldestMessage > 120` on `apex-events-queue`
  - EC2 CPUUtilization > 80%

## 6. Estimated Resource Usage (Indicative Only)

- Compute: 1x `t3.small` EC2 instance (2 vCPU, 2 GB RAM)
- DynamoDB / SQS / S3 / SNS: On-demand / pay-per-request; actual costs depend on event volume, retention, and AWS Free Tier eligibility.
