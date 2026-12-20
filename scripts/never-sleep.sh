#!/usr/bin/env bash
# Keep a Raspberry Pi (Raspberry Pi OS / Debian) awake forever: no suspend or hibernate, no screen blanking,
# no Wi-Fi power save. Idempotent; needs sudo. Run once at install; `scripts/never-sleep.sh --check` reports.
set -euo pipefail
export PATH="$PATH:/usr/sbin:/sbin"

check() {
  echo "sleep targets: $(systemctl is-enabled sleep.target suspend.target hibernate.target hybrid-sleep.target 2>/dev/null | tr '\n' ' ')"
  echo "logind: $(grep -hE '^(HandleSuspendKey|HandleLidSwitch|IdleAction)' /etc/systemd/logind.conf.d/*.conf 2>/dev/null | tr '\n' ' ')"
  for i in $(iw dev 2>/dev/null | awk '/Interface/{print $2}'); do echo "wifi $i: $(iw dev "$i" get power_save 2>/dev/null)"; done
  echo "console blank: $(cat /sys/module/kernel/parameters/consoleblank 2>/dev/null) (0 = off)"
}
if [ "${1:-}" = "--check" ]; then check; exit 0; fi

# 1. suspend / hibernate can never happen
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target suspend-then-hibernate.target
sudo mkdir -p /etc/systemd/logind.conf.d
sudo tee /etc/systemd/logind.conf.d/never-sleep.conf >/dev/null <<'CONF'
[Login]
HandleSuspendKey=ignore
HandleHibernateKey=ignore
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
IdleAction=ignore
CONF

# 2. no screen blanking (desktop and console)
if command -v raspi-config >/dev/null; then sudo raspi-config nonint do_blanking 1 || true; fi
CMDLINE=/boot/firmware/cmdline.txt; [ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
if [ -f "$CMDLINE" ] && ! grep -q consoleblank=0 "$CMDLINE"; then sudo sed -i '1 s/$/ consoleblank=0/' "$CMDLINE"; fi

# 3. Wi-Fi power save off (now and on every boot)
if [ -d /etc/NetworkManager/conf.d ]; then
  printf '[connection]\nwifi.powersave = 2\n' | sudo tee /etc/NetworkManager/conf.d/wifi-powersave-off.conf >/dev/null
fi
sudo tee /etc/systemd/system/wifi-powersave-off.service >/dev/null <<'UNIT'
[Unit]
Description=Turn Wi-Fi power save off
After=network.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'for i in $(iw dev | awk "/Interface/{print \\$2}"); do iw dev $i set power_save off; done'

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now wifi-powersave-off.service
check
