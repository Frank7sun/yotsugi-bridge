#!/usr/bin/env bash
# Recovery helper: (re)install the systemd unit from this repository and
# make sure the Gateway client is running. Useful on hosts where /etc is
# ephemeral (VM replacement etc.). Safe to run repeatedly; silent when
# already healthy. Requires root (or passwordless sudo) for systemctl.
set -euo pipefail
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_SRC="$REPO_DIR/systemd/yotsugi-bridge.service"
UNIT_DST="/etc/systemd/system/yotsugi-bridge.service"
if ! cmp -s "$UNIT_SRC" "$UNIT_DST" 2>/dev/null; then
  cp "$UNIT_SRC" "$UNIT_DST"
  systemctl daemon-reload
  systemctl enable yotsugi-bridge.service >/dev/null 2>&1 || true
fi
if ! systemctl is-active --quiet yotsugi-bridge.service; then
  systemctl start yotsugi-bridge.service
  echo "started yotsugi-bridge"
fi
