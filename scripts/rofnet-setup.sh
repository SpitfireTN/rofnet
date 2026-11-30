#!/bin/bash
ROFNET_CFG="${ROFNET_CFG:-$(cd "$(dirname "$0")/.." && pwd)/config.sh}"; . "$ROFNET_CFG"
# Install the ROFNET hourly sync on ${C128_HOST}. Run ON ${C128_HOST}.
set -e
RN=${ROFNET_DIR}
# 1. deploy cmdhd_seq.py to ${DS2_HOST} (DS2 NET.ONELINERS extraction)
ssh -o ConnectTimeout=15 ${DS2_HOST} 'mkdir -p ${DS2_ROFNET_DIR}'
scp -q "$RN/cmdhd_seq.py" ${DS2_HOST}:${DS2_ROFNET_DIR}/
ssh -o ConnectTimeout=15 ${DS2_HOST} "python3 -c \"import sys;sys.path.insert(0,'${DS2_ROFNET_DIR}');import cmdhd_seq;print('${DS2_HOST} extract OK:',len(cmdhd_seq.read_enet_oneliners('${DS2_IMAGE}')),'bytes')\""
# 2. install systemd user units
mkdir -p ~/.config/systemd/user
cp "$RN/rofnet-sync.service" "$RN/rofnet-sync.timer" ~/.config/systemd/user/
chmod +x "$RN/rofnet-hourly.sh"
systemctl --user daemon-reload
systemctl --user enable --now rofnet-sync.timer
echo "=== timer installed ==="
systemctl --user list-timers rofnet-sync.timer --no-pager || true
echo "=== first manual run (should be no-op: wall already current) ==="
"$RN/rofnet-hourly.sh" || true
tail -n 3 "$RN/rofnet.log" 2>/dev/null || echo "(no log yet)"
echo "ROFNET hourly sync installed."
