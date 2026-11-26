#!/bin/sh
# Install autodash as a service of your own account (no sudo), on Linux with systemd.
#   deploy/install-user.sh RECORDS_DIR [PORT] [TITLE]
# The code is copied to ~/.local/share/autodash/app and the database kept at
# ~/.local/share/autodash/auto.db. Files added from the page are saved in RECORDS_DIR.
# For it to run while you are logged out: sudo loginctl enable-linger $USER (once).
set -eu
RECORDS=$(cd "${1:?give the records folder, for example ~/auto_records}" && pwd)
PORT=${2:-9390}
TITLE=$(printf '%s' "${3:-Auto Records}" | tr -d '"%\\')
HERE=$(cd "$(dirname "$0")/.." && pwd)
APP=$HOME/.local/share/autodash/app
mkdir -p "$APP" "$HOME/.config/systemd/user"
rm -rf "$APP/autodash"
cp -r "$HERE/autodash" "$APP/"
find "$APP" -name __pycache__ -prune -exec rm -rf {} +
cat > "$HOME/.config/systemd/user/autodash.service" <<UNIT
[Unit]
Description=Auto records dashboard (autodash)
After=network-online.target

[Service]
WorkingDirectory=$APP
Environment=PYTHONPATH=$APP
ExecStart=/usr/bin/python3 -m autodash serve --db $HOME/.local/share/autodash/auto.db --records "$RECORDS" --port $PORT --host 0.0.0.0 --title "$TITLE"
UMask=0077
Restart=always
RestartSec=5
NoNewPrivileges=yes

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable autodash >/dev/null 2>&1
systemctl --user restart autodash
sleep 2
systemctl --user is-active autodash
echo "autodash: http://$(hostname -I | awk '{print $1}'):$PORT"
[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ] || echo "note: run 'sudo loginctl enable-linger $USER' once so it keeps running when you log out"
