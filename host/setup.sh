#!/usr/bin/env bash
# INTERCOM board setup: run once on the UNO Q, as root, from the app folder.
#
#   cd ~/ArduinoApps/intercom && sudo ./host/setup.sh            # install, hotspot configured but off
#   sudo ./host/setup.sh --hotspot-on                            # ...and switch to the hotspot now
#   sudo ./host/setup.sh --hotspot-off                           # back to your saved Wi-Fi (no reinstall)
#   sudo ./host/setup.sh --uninstall
#   sudo SSID=MY-INTERCOM PASSWORD=secret123 ./host/setup.sh     # other credentials
#
# What it sets up (all removed again with --uninstall):
#   * a NetworkManager access point, "intercom-ap", with the SSID and password
#     from tools/wifi.local.env if you made one, else the public demo ones in
#     tools/wifi.env. They must match the QR code embossed on the top panel.
#   * wildcard DNS while the hotspot is up (every name -> the board) and the
#     RFC 8910 captive-portal DHCP option, so phones pop the settings page open
#   * intercom-host.service: the helper the app talks to (clock from your phone,
#     hotspot on/off, Wi-Fi) and the port-80 redirect to the web UI on port 7000
#   * `intercom-portal on|off|status` to switch between the hotspot and your Wi-Fi
#
# The UNO Q has one Wi-Fi radio: on the hotspot it's off your home network.
# Do the first start of the app (it downloads the speech and LLM models) on
# your home Wi-Fi, then turn the hotspot on. After that it needs no internet.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(cd "$HERE/.." && pwd)"
RUN_AS="${SUDO_USER:-arduino}"
RUN_UID="$(id -u "$RUN_AS")"
CON="intercom-ap"
AP_IP="${AP_IP:-10.42.0.1}"
APP_PORT="${APP_PORT:-7000}"
IFACE="${IFACE:-wlan0}"
DNS_CONF=/etc/NetworkManager/dnsmasq-shared.d/intercom.conf
UNIT=/etc/systemd/system/intercom-host.service

MODE="${1:-}"
case "$MODE" in
  ""|--hotspot-on|--hotspot-off|--uninstall) ;;
  -h|--help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "unknown option '$MODE': use --hotspot-on, --hotspot-off, --uninstall or nothing"; exit 1 ;;
esac

[[ $EUID -eq 0 ]] || { echo "Run it with sudo: sudo $0 $*"; exit 1; }
command -v nmcli >/dev/null || { echo "NetworkManager (nmcli) not found"; exit 1; }

have_models() { find "$APP_DIR/models" -name model.bin 2>/dev/null | grep -q .; }

if [[ "$MODE" == "--hotspot-off" ]]; then
  [[ -x /usr/local/bin/intercom-portal ]] || { echo "Not installed yet: run sudo $0 first"; exit 1; }
  exec /usr/local/bin/intercom-portal off
fi

if [[ "$MODE" == "--hotspot-on" && -z "${FORCE:-}" ]] && ! have_models; then
  echo "The speech model isn't downloaded yet ($APP_DIR/models has no model)."
  echo "On the hotspot the board is off your home Wi-Fi and can't fetch it. Start the"
  echo "app once on home Wi-Fi, wait until its web page says speech-to-text is ready,"
  echo "then run this again. (FORCE=1 to switch anyway.)"
  exit 1
fi

if [[ "$MODE" == "--uninstall" ]]; then
  systemctl disable --now intercom-host.service 2>/dev/null || true
  rm -f "$UNIT" "$DNS_CONF" /usr/local/bin/intercom-portal
  rm -rf /etc/intercom
  nmcli con delete "$CON" >/dev/null 2>&1 || true
  systemctl daemon-reload
  echo "INTERCOM host setup removed."
  exit 0
fi

ENV_FILE="$APP_DIR/tools/wifi.local.env"
[[ -f "$ENV_FILE" ]] || ENV_FILE="$APP_DIR/tools/wifi.env"
if [[ -f "$ENV_FILE" ]]; then
  ENV_SSID=$(sed -n 's/^SSID=//p' "$ENV_FILE")
  ENV_PASSWORD=$(sed -n 's/^PASSWORD=//p' "$ENV_FILE")
fi
SSID="${SSID:-${ENV_SSID:-INTERCOM}}"
PASSWORD="${PASSWORD:-${ENV_PASSWORD:-}}"
[[ ${#PASSWORD} -ge 8 ]] || { echo "PASSWORD must be at least 8 characters (set it in tools/wifi.local.env)"; exit 1; }

echo "==> access point '$SSID' on $IFACE ($AP_IP), from $(basename "$ENV_FILE")"
nmcli -t -f NAME con show | grep -qx "$CON" && nmcli con delete "$CON" >/dev/null
nmcli con add type wifi ifname "$IFACE" con-name "$CON" autoconnect no ssid "$SSID" \
  802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 \
  ipv4.method shared ipv4.addresses "$AP_IP/24" ipv6.method disabled \
  wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASSWORD" wifi-sec.proto rsn \
  wifi-sec.pairwise ccmp wifi-sec.group ccmp >/dev/null

echo "==> wildcard DNS + captive portal DHCP option"
install -d "$(dirname "$DNS_CONF")"
cat > "$DNS_CONF" <<EOF
# INTERCOM hotspot: every name resolves to the board, so phones open the portal
address=/#/$AP_IP
# RFC 8910 captive portal URI (iOS 14+, Android 11+)
dhcp-option=114,"http://$AP_IP/"
no-resolv
dhcp-rapid-commit
dhcp-authoritative
EOF

install -d /etc/intercom
cat > /etc/intercom/portal.env <<EOF
SSID=$SSID
CON=$CON
AP_IP=$AP_IP
APP_PORT=$APP_PORT
EOF
chmod 644 /etc/intercom/portal.env

echo "==> host helper (clock, hotspot, Wi-Fi, port 80 -> web UI)"
install -d "$APP_DIR/data"
chown "$RUN_AS:$RUN_AS" "$APP_DIR/data"
cat > "$UNIT" <<EOF
[Unit]
Description=INTERCOM host helper: clock from the phone, hotspot, captive portal redirect
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Environment=INTERCOM_APP_DIR=$APP_DIR
Environment=APP_PORT=$APP_PORT
Environment=AP_IP=$AP_IP
Environment=RUN_AS_UID=$RUN_UID
ExecStart=/usr/bin/python3 $HERE/intercom_host.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

cat > /usr/local/bin/intercom-portal <<'EOF'
#!/usr/bin/env bash
# intercom-portal on|off|status: the INTERCOM hotspot, or back to your saved Wi-Fi
set -euo pipefail
source /etc/intercom/portal.env
case "${1:-status}" in
  on)  nmcli con modify "$CON" connection.autoconnect yes connection.autoconnect-priority 100
       nmcli con up "$CON"; echo "hotspot '$SSID' up: portal at http://$AP_IP/" ;;
  off) nmcli con modify "$CON" connection.autoconnect no
       nmcli con down "$CON" >/dev/null 2>&1 || true
       echo "hotspot off: NetworkManager rejoins your saved Wi-Fi" ;;
  status) state=$(nmcli -t -f GENERAL.STATE con show "$CON" 2>/dev/null | cut -d: -f2)
       echo "hotspot: ${state:-down}   ssid: $SSID   portal: http://$AP_IP/"
       systemctl is-active --quiet intercom-host && echo "helper: running" || echo "helper: stopped" ;;
  *) echo "usage: intercom-portal on|off|status"; exit 1 ;;
esac
EOF
chmod 755 /usr/local/bin/intercom-portal

systemctl daemon-reload
systemctl enable intercom-host.service >/dev/null
systemctl restart intercom-host.service
sleep 1
systemctl is-active --quiet intercom-host.service && echo "    helper running" || { echo "    helper didn't start: journalctl -u intercom-host -e"; exit 1; }

if [[ "$MODE" == "--hotspot-on" ]]; then
  /usr/local/bin/intercom-portal on
fi

if nmcli -t -f NAME con show --active | grep -qx "$CON"; then
  STATE="ON (back to your Wi-Fi with: sudo intercom-portal off)"
else
  STATE="off (turn it on with: sudo intercom-portal on)"
fi
cat <<EOF

Done.
  Hotspot   $SSID  $STATE
  Portal    http://$AP_IP/  (any http:// address works while you're on the hotspot)
  QR text   WIFI:T:WPA;S:$SSID;P:<password from $(basename "$ENV_FILE")>;;
EOF
if ! have_models; then
  echo
  echo "Start the app once on your home Wi-Fi so it can download its models before using the hotspot."
fi
