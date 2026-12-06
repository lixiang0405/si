#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID != 0 || $# != 0 ]]; then
    echo 'Usage: sudo bash deploy/install-qq-recovery.sh' >&2
    exit 2
fi
if ! id siqq >/dev/null 2>&1 || ! id sibot >/dev/null 2>&1 || [[ ! -f /srv/siqq/config/webui.json ]]; then
    echo 'Install AstrBot and NapCat first using the README.' >&2
    exit 1
fi
if ! /usr/bin/python3 -c 'import qrcode' >/dev/null 2>&1; then
    echo 'Install python3-qrcode with apt before continuing.' >&2
    exit 1
fi

deploy_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
script_dir=/srv/sibot/outputs/qq-private-login
units=(
    sibot-qq-private-login.socket
    sibot-qq-private-login.service
    sibot-qq-keepalive.timer
    sibot-qq-keepalive.service
)
unit_paths=()
for unit in "${units[@]}"; do
    unit_paths+=("$deploy_dir/systemd/$unit")
done

systemd-analyze verify "${unit_paths[@]}"
install -d -m 0755 -o root -g root "$script_dir"
install -m 0644 -o root -g root "$deploy_dir/qq/"{bridge,keepalive}.py "$script_dir/"
install -m 0644 -o root -g root "${unit_paths[@]}" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now sibot-qq-private-login.socket
systemctl try-restart sibot-qq-private-login.service sibot-qq-keepalive.timer
echo 'Private QQ recovery socket installed. The keepalive timer is opt-in.'
