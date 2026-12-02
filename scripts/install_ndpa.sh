#!/usr/bin/env bash
# NDPA Audit clean customer installer. Author: Oluwamayowa.
# Deploys exactly one systemd unit: ndpa-audit.service.
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
  echo 'Run as root: sudo bash scripts/install_ndpa.sh' >&2
  exit 1
fi
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if [[ "$ROOT" != '/opt/ndpa-audit' ]]; then
  echo 'Clone this repository into /opt/ndpa-audit before installing.' >&2
  exit 1
fi
if [[ -e /etc/ndpa-audit.env || -e /etc/systemd/system/ndpa-audit.service || -e /var/lib/ndpa-audit/ndpa.sqlite3 ]]; then
  echo 'NDPA appears to be configured already. Installer is for NEW servers only; no files were overwritten.' >&2
  exit 1
fi
if [[ ! -f "$ROOT/manage.py" || ! -f "$ROOT/ndpa_app/runner.py" ]]; then
  echo 'Required NDPA source files are missing.' >&2
  exit 1
fi

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y python3 python3-venv python3-pip python3-dev build-essential git curl
if ! id ndpaaudit >/dev/null 2>&1; then
  useradd --system --user-group --home-dir /var/lib/ndpa-audit --shell /usr/sbin/nologin ndpaaudit
fi
install -d -o ndpaaudit -g ndpaaudit -m 0700 /var/lib/ndpa-audit /var/lib/ndpa-audit/uploads
python3 -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install -r "$ROOT/requirements.txt"
"$ROOT/.venv/bin/python" -m pip check
"$ROOT/.venv/bin/python" -m compileall -q "$ROOT/ndpa_app" "$ROOT/manage.py"
"$ROOT/.venv/bin/python" - <<'PY'
import os
import secrets
from cryptography.fernet import Fernet
path='/etc/ndpa-audit.env'
settings={
 'NDPA_SECRET_KEY': secrets.token_urlsafe(48),
 'NDPA_ENCRYPTION_KEY': Fernet.generate_key().decode(),
 'NDPA_DATABASE':'/var/lib/ndpa-audit/ndpa.sqlite3',
 'NDPA_UPLOAD_DIR':'/var/lib/ndpa-audit/uploads',
 'NDPA_BIND':'0.0.0.0:3215',
 'NDPA_HTTPS':'0',
 'NDPA_TRUST_PROXY':'0',
 'NDPA_UPLOAD_MB':'8',
}
fd=os.open(path, os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
with os.fdopen(fd,'w') as stream:
    for key,value in settings.items():
        stream.write(f'{key}={value}\n')
print('Private environment created; no publisher-side licensing configuration required.')
PY
set -a
# This file contains only keys generated locally with shell-safe URL-safe values.
# shellcheck disable=SC1091
source /etc/ndpa-audit.env
set +a
cd "$ROOT"
runuser -u ndpaaudit -- "$ROOT/.venv/bin/python" manage.py init-db
printf '\nCreate the first administrator (email is requested after the first login):\n'
runuser -u ndpaaudit -- "$ROOT/.venv/bin/python" manage.py create-admin --username admin
install -m 0644 "$ROOT/deploy/ndpa-audit.service" /etc/systemd/system/ndpa-audit.service
systemctl daemon-reload
systemctl enable --now ndpa-audit.service
printf '\nNDPA installation completed. Only ndpa-audit.service was installed.\n'
ls -l /etc/systemd/system/ndpa-audit.service
systemctl status ndpa-audit.service --no-pager || true
printf '\nTest: http://SERVER_IP:3215/admin/login (test with non-sensitive data; HTTPS required for real use).\n'
