#!/bin/sh
# Install or update lan-scanner-service as a systemd service. Run from the repo: sudo ./install.sh
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo ./install.sh"; exit 1; }
cd "$(dirname "$0")"

install -d /opt/lan-scanner-service/static
install -m 644 server.py LICENSE /opt/lan-scanner-service/
install -m 644 static/* /opt/lan-scanner-service/static/
install -m 644 deploy/lan-scanner.service /etc/systemd/system/lan-scanner.service

if [ ! -e /etc/default/lan-scanner ]; then
  install -m 644 deploy/lan-scanner.env.example /etc/default/lan-scanner
  echo "Created /etc/default/lan-scanner. Set SCANNER_DEVICE there, then run: systemctl restart lan-scanner"
fi

systemctl daemon-reload
systemctl enable lan-scanner >/dev/null 2>&1
systemctl restart lan-scanner
PORT=$(sed -n 's/^PORT=//p' /etc/default/lan-scanner | tail -n1)
echo "lan-scanner is $(systemctl is-active lan-scanner) on port ${PORT:-8090}"
