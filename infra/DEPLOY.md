# RelayGrid private demo in Mumbai

Use a personal AWS account in ap-south-1. One Amazon Linux 2023 t3.micro runs Waitress and the SQS worker. The app listens only on loopback. An SSH tunnel lets your laptop reach it. Public devices will need a separate HTTPS endpoint later.

## 1. Prepare

Check remaining credits and set a billing alert in AWS Budgets. EC2, public IPv4, EBS, storage and API calls can consume credits or incur charges. A budget alert does not stop usage.

From the project root in PowerShell run `python infra/build_demo.py`. This builds two files in dist without contacting AWS. The bundle includes working copies of tracked application files. Keep secrets in environment variables.

In EC2 in Mumbai, create an RSA key pair named `relaygrid-demo` in PEM format. Keep the downloaded file private in Downloads. Find your public IPv4 using the EC2 security group editor's **My IP** option without saving a new group.

## 2. Create the stack

In [Mumbai CloudFormation](https://ap-south-1.console.aws.amazon.com/cloudformation/home?region=ap-south-1#/stacks/create/template), choose Create stack, upload a template file and select **dist/relaygrid.json**. Name the stack `relaygrid-demo`.

- Select the default VPC and a public subnet within it with a route to an internet gateway.
- Select your key pair. Leave Image at the Amazon Linux default.
- Set ClientIPv4 to your current public IPv4 followed by /32. Only port 22 is allowed from this address.
- Review the generated instance role and acknowledge IAM creation. Submitting starts billable resources. Wait for CREATE_COMPLETE, then copy ServerIP from Outputs.

The runtime role uses temporary instance credentials. No AWS access keys, local .env, emulator, or local accounts are uploaded. The instance generates application secrets in /etc/relaygrid.env on first boot. Do not run init_aws.py on EC2.

## 3. Install and connect

From the project root in PowerShell, replace the address and adjust the key path if needed. Confirm the SSH host fingerprint against the instance system log before accepting it.

```powershell
$server = "REPLACE_WITH_SERVER_IP"
$key = "$HOME\Downloads\relaygrid-demo.pem"
scp -i $key dist/relaygrid.tar.gz "ec2-user@${server}:relaygrid.tar.gz"
ssh -i $key "ec2-user@$server" 'set -e && dir=$(mktemp -d) && tar -xzf relaygrid.tar.gz -C "$dir" && sudo bash "$dir/infra/install.sh"'
```

Look for healthy, then two active services. If installation fails, inspect `sudo journalctl -u relaygrid@api -u relaygrid@worker -n 60` on EC2. Reinstalling creates a fresh release under /opt and preserves the environment file. Old releases take up disk space.

```powershell
ssh -i $key -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18000:127.0.0.1:8000 "ec2-user@$server"
```

Keep this terminal open. Use Chrome at [localhost](http://localhost:18000/) for secure cookies on localhost. Check [/api/v1/health](http://localhost:18000/api/v1/health) for cloud mode and three successful checks.

## 4. Verify ingestion and persistence

Register a new account, sign in, add a device, and send a device update from the portal. Check that it reaches PROCESSED in Events and that S3 contains a raw object. Restart both services with `sudo systemctl restart relaygrid@api relaygrid@worker`. Sign in again and verify the device and event remain. The admin simulation endpoint is local-only. Use a registered device through the tunnel for the cloud demo.

Optional weather imports require OPENWEATHER_API_KEY. Set it with `sudoedit /etc/relaygrid.env` on the instance and restart the API. Password reset email requires separate SMTP settings. The SNS subscription delivers to the stack's SQS inbox.

## 5. End the session

Close the tunnel with Ctrl+C. Stop the instance in EC2 to pause compute between demos. EBS and other resources remain. On restart check the current public IP in EC2 and reopen the tunnel. Update ClientIPv4 through CloudFormation if your laptop's public IP changes.

Deleting the stack removes the instance, queues and topic, including pending messages and instance secrets. It retains the seven DynamoDB tables and S3 archive to protect user data. A new stack creates new tables. Review retained resources and any CloudFormation upload bucket separately before removing unwanted data. Check Billing after cleanup.
