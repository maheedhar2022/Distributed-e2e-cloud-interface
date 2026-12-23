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

## Automatically deploy the original main branch

This optional updater follows only the public GitHub repository
`maheedhar2022/Distributed-e2e-cloud-interface` on `main`. Local commits, forks,
feature branches and open PRs do not trigger deployments. Treat write access to
that branch as permission to run application code under the EC2 instance role.
Review branch permissions before enabling it.

Use this with the systemd services created by infra/install.sh. The host needs
outbound HTTPS to GitHub and PyPI, Python 3.11, and the existing API on loopback
port 8000. SSH must work with noninteractive sudo. From the checkout containing
this script, run once in PowerShell and select the private key when prompted.

```powershell
python infra/auto_deploy.py setup --host ec2-user@3.110.197.45
```

Use the current SSH username and address if different. Supply an explicit
`--key "path-to-key.pem"` on systems without Tk. Verify the host fingerprint on
first connection. The key stays on your laptop. If the service layout differs,
the setup check stops and lists candidate service names. Do not run install.sh
over a custom production deployment to bypass this check.

The first check deploys the latest main release, including replacing any
server-only code changes. The initial release directory stays on disk. The
updater checks every two minutes after each run and stages changed code and
dependencies in a new directory before switching the active symlink. Both
services restart briefly. A failed health check restores the previous link
and restarts both services. A rejected commit is skipped until main changes
or the failed marker is cleared. Build errors leave the active release in place.

The updater does not modify /etc/relaygrid.env, CloudFormation, IAM, the
reverse proxy, or the local Wi-Fi agent. Database changes and messages
processed by new code cannot be undone by code rollback. Run the setup command
again to update the host updater itself. Refresh an already-open browser page
after deployment. If the reverse proxy serves static files directly, point
its static alias at /opt/relaygrid/static/ and configure cache revalidation.

Check the running commit and logs on EC2. The health endpoint includes
revision once main contains the matching health endpoint change.

```bash
sudo systemctl status relaygrid-deploy.timer
sudo journalctl -u relaygrid-deploy -n 40 --no-pager
cat /opt/relaygrid/.relaygrid-revision
curl -fsS http://127.0.0.1:8000/api/v1/health
```

To pause future deployments, run `sudo systemctl disable --now relaygrid-deploy.timer`.
Allow any current release to finish. To resume, run
`sudo systemctl enable --now relaygrid-deploy.timer`. To retry a rejected
revision after fixing the cause, remove only the rejection marker with
`sudo rm -f /opt/relaygrid-deploy/failed` and run
`sudo systemctl start relaygrid-deploy.service`.
