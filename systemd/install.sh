#!/usr/bin/env bash
# Install all Envoy systemd user units and reload the daemon.
# Run from the repo root or from systemd/:
#   bash systemd/install.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"

mkdir -p "${SYSTEMD_USER_DIR}"

echo "Installing unit files to ${SYSTEMD_USER_DIR} ..."
cp "${SCRIPT_DIR}"/envoy-*.service "${SCRIPT_DIR}"/envoy-*.timer "${SYSTEMD_USER_DIR}/"

echo "Reloading systemd user daemon ..."
systemctl --user daemon-reload

echo "Enabling units ..."
# Persistent services (run continuously)
systemctl --user enable envoy-dashboard.service envoy-frontend.service envoy-orchestrator.service

# Timer-driven oneshots
systemctl --user enable \
    envoy-email-monitor.timer \
    envoy-offerzen.timer \
    envoy-scoring.timer \
    envoy-applying.timer \
    envoy-vcs-monitor.timer

echo ""
echo "Done. To start everything now:"
echo "  systemctl --user start envoy-dashboard.service envoy-frontend.service envoy-orchestrator.service"
echo "  systemctl --user start envoy-email-monitor.timer envoy-offerzen.timer envoy-scoring.timer envoy-applying.timer"
