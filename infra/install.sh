#!/bin/bash
# Run on a fresh Amazon Linux 2023 host after extracting the bundle.
set -euo pipefail
cd "$(dirname "$0")/.."
cloud-init status --wait
for key in SECRET_KEY ADMIN_API_KEY EDGE_API_KEYS; do
    grep -Eq "^$key=[0-9a-f]{64}$" /etc/relaygrid.env
done
dnf install -y python3.11 python3.11-pip
id relaygrid >/dev/null 2>&1 || useradd --system --shell /sbin/nologin relaygrid
release=$(mktemp -d /opt/relaygrid-release.XXXXXXXX)
chmod 755 "$release"
cp -R app templates static run_api.py run_worker.py requirements.txt "$release/"
chmod -R a+rX "$release"
python3.11 -m venv "$release/venv"
"$release/venv/bin/python" -m pip install -r "$release/requirements.txt"
cat >/etc/systemd/system/relaygrid@.service <<'UNIT'
[Unit]
Description=RelayGrid %i
After=network-online.target
Wants=network-online.target

[Service]
User=relaygrid
WorkingDirectory=/opt/relaygrid
EnvironmentFile=/etc/relaygrid.env
ExecStart=/opt/relaygrid/venv/bin/python -u run_%i.py
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
ln -sfnT "$release" /opt/relaygrid
systemctl daemon-reload
systemctl enable relaygrid@api relaygrid@worker
systemctl restart relaygrid@api relaygrid@worker
curl --retry 12 --retry-delay 3 --retry-connrefused -fsS http://127.0.0.1:8000/api/v1/health
systemctl is-active relaygrid@api relaygrid@worker
