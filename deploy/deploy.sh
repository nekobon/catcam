#!/bin/sh
# Deploy the code to the Pi and restart the service.
# Usage: deploy/deploy.sh [user@host]   (default yu@100.69.149.49)
# Code goes to /opt/nekocam (root-owned, read-only for the service).
# Data stays in /var/lib/nekocam. Settings: /etc/default/nekocam (main camera)
# and /etc/default/nekocam-NAME (extra cameras, see deploy/add-camera.sh).
set -eu
HOST=${1:-yu@100.69.149.49}
cd "$(dirname "$0")/.."
rsync -a --delete --exclude .venv --exclude data --exclude footage --exclude .git \
  --exclude __pycache__ ./ "$HOST:nekocam-src/"
# -t: sudo on the Pi asks for yu's password in this terminal.
ssh -t "$HOST" 'set -eu
  sudo rsync -a --delete --chown=root:root --exclude .venv nekocam-src/ /opt/nekocam/
  [ -x /opt/nekocam/.venv/bin/python ] || sudo python3 -m venv /opt/nekocam/.venv
  sudo /opt/nekocam/.venv/bin/pip install -q --require-virtualenv -r /opt/nekocam/requirements.txt
  sudo /opt/nekocam/.venv/bin/python -m compileall -q /opt/nekocam/nekocam
  sudo install -m 644 /opt/nekocam/deploy/nekocam.service /opt/nekocam/deploy/nekocam@.service \
    /etc/systemd/system/
  sudo systemctl daemon-reload
  # The main camera plus every enabled extra camera (nekocam@NAME).
  units="nekocam.service $(ls /etc/systemd/system/multi-user.target.wants/ | grep "^nekocam@" || true)"
  sudo systemctl restart $units
  sleep 3
  for u in $units; do echo "$u: $(systemctl is-active $u)"; done'
