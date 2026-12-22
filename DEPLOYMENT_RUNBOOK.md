# RelayGrid AWS Deployment Runbook

This runbook prepares RelayGrid for a first public AWS deployment. It uses the current code path: HTTPS API → SQS → worker → DynamoDB, with S3 archives and SNS alerts. It does not claim EventBridge is implemented; add EventBridge routing as a separate project step if it is required for the final design.

## Recommended first deployment

For a project demo, start with one EC2 instance running two managed services:

- **API service:** Waitress serves the Flask app behind an HTTPS Application Load Balancer.
- **Worker service:** a separate systemd service polls SQS and runs reconciliation.
- **AWS-managed services:** SQS plus DLQ, DynamoDB tables and indexes, S3 archive bucket, and SNS topic.
- **Access:** Systems Manager Session Manager for administration; no public SSH port.
- **Identity:** an EC2 instance profile with only the permissions needed by the API and worker.
- **TLS:** an ACM certificate attached to the load balancer. The public hostname must resolve to the load balancer.

This keeps the first deployment small while retaining the asynchronous queue boundary. The API and worker can be separated onto different instances later without changing the event contract.

## Values needed before creating AWS resources

Record these values in a private deployment worksheet; do not commit secrets to this repository.

| Value | Needed for |
|---|---|
| AWS account and preferred region | Resource ownership and placement |
| Public hostname, such as `events.example.com` | Browser access and HTTPS producer endpoint |
| ACM certificate ARN for that hostname, or permission to request one | HTTPS load balancer |
| Unique S3 bucket name | Event and benchmark archives |
| Monthly spending limit | EC2, load balancer, data transfer, storage and requests |
| SMTP sender configuration, if password recovery email is required | Account recovery |
| OpenWeather key, if the weather demo is enabled | Optional weather feature; keep server-side only |

Do not use the example local secrets from `.env.example` in AWS. In cloud mode, set a unique Flask `SECRET_KEY` and administrator credential using AWS Secrets Manager or another managed secret store. Use an instance profile for AWS API access; do not install long-lived AWS access keys on EC2.

## Before deployment

1. Confirm that the AWS account and region are correct and configure a budget alert.
2. Decide whether the first demo uses the existing **SQS-only** route or whether EventBridge is a blocking requirement. The current API sends directly to SQS.
3. Create or select the public DNS name and verify that its ACM certificate is issued in the same region as the load balancer.
4. Check the required resource names in `app/config.py`. Set a globally unique archive bucket name and unique queue/table names if the account already has similarly named resources.
5. Decide how an administrator will be provisioned. Prefer a named administrator account; reserve the shared admin key for controlled local use.

## Infrastructure to provision

Use CloudFormation, CDK or Terraform to provision and review infrastructure before applying it. The deployment definition should include:

- VPC subnets across at least two availability zones, an internet-facing HTTPS load balancer, and a private EC2 subnet.
- A load balancer security group accepting HTTPS only. An EC2 security group accepting application traffic only from the load balancer. No inbound SSH.
- An EC2 instance profile for SSM, SQS, DynamoDB, S3 and SNS access. Scope resources and actions to this deployment.
- SQS main queue with redrive policy and DLQ, with visibility timeout above the worker's maximum processing time.
- DynamoDB tables and the owner indexes required by the API, with on-demand billing and point-in-time recovery enabled for a demo deployment.
- A private S3 archive bucket with block-public-access enabled, encryption and lifecycle/retention settings.
- An SNS topic for operational alerts.
- CloudWatch log groups, basic alarms for unhealthy targets, DLQ messages, and high queue age.
- Secrets Manager entries for the Flask secret, administrator credential, and optional provider/SMTP secrets.

Do not rely on `infra/init_aws.py` as the production deployment definition. It is useful for local initialization, but cloud resources should be reviewed and repeatable through infrastructure as code, with explicit names, IAM policy, encryption and retention.

## Application configuration

The EC2 services need a private environment file or secret-loading wrapper with at least:

```text
APP_ENV=cloud
API_HOST=0.0.0.0
API_PORT=8000
AWS_REGION=<deployment-region>
SECRET_KEY=<unique-secret-loaded-at-startup>
ADMIN_API_KEY=<unique-secret-loaded-at-startup>
S3_BUCKET_NAME=<unique-private-bucket>
```

Set the SQS, DynamoDB and SNS names to match the provisioned resources. Leave `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` unset so Boto3 uses the EC2 role. Set `SESSION_COOKIE_SECURE` behavior through `APP_ENV=cloud`, and terminate TLS at the load balancer.

## Service setup on EC2

1. Install the supported Python version and dependencies from `requirements.txt` in a virtual environment.
2. Check out the selected release/commit, not an unpinned moving branch.
3. Create one systemd unit for `python run_api.py` and one for `python run_worker.py`.
4. Give both units the same non-secret resource configuration and access to only the secrets they need.
5. Set `Restart=on-failure`, a bounded restart delay, a non-root service user, and writable directories only for logs/cache as required.
6. Use load balancer target health checks against `/api/v1/health` and verify the API returns a healthy response before sending events.
7. Provision the first named admin account through a controlled SSM session. Never paste credentials into user-data or commit them.

## Deployment verification

Complete these checks before sharing the URL:

- Open the site at the HTTPS hostname and confirm the login cookie is secure.
- Register a normal user and verify an unrelated user cannot read that account's devices or events.
- Provision a named admin and check admin-only views.
- Register a device, copy its one-time key, and run the CLI `--check` command from a different network.
- Send one valid event and verify `202`, SQS delivery, worker processing, and the DynamoDB result.
- Send duplicate, malformed, delayed and out-of-order scenarios; confirm clear outcomes and audit records.
- Stop the worker service, enqueue valid events, restart the worker, and verify the queue drains without loss.
- Send a controlled poison message and verify it reaches the DLQ and the admin replay path is audited.
- Confirm no application secrets, device keys or user passwords appear in logs, Git history, user-data or public S3 objects.
- Check CloudWatch alarms, queue age, DLQ count, instance health and a cost budget alarm.

## Rollback

Keep the previously deployed release and infrastructure configuration available. Roll back the application release through the deployment process, then verify the API health check, worker service and queue drain. Do not delete or recreate DynamoDB tables during an application rollback. Back up or export data before any schema migration that changes keys or indexes.

## Deployment status

- [ ] Region and account selected
- [ ] Cost limit and budget alert set
- [ ] Domain and issued ACM certificate ready
- [ ] Infrastructure-as-code template reviewed
- [ ] IAM instance profile reviewed
- [ ] Secrets created outside Git
- [ ] API and worker services installed
- [ ] HTTPS, account isolation and failure-recovery checks passed
- [ ] Benchmark captured with cloud configuration and commit ID

