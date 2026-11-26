#!/bin/sh
# Install autodash as a service on this Linux machine (run with sudo from the project folder).
#   sudo deploy/install.sh RECORDS_DIR [PORT] [TITLE]
# The dashboard listens on the network at PORT (default 9390); the records folder is only read.
set -eu
RECORDS=${1:?give the records folder, for example /home/you/Documents/Auto}
PORT=${2:-9390}
TITLE=${3:-Auto Records}
OWNER=$(stat -c %U "$RECORDS")
[ -d "$RECORDS" ] || { echo "no folder at $RECORDS"; exit 1; }
mkdir -p /opt/autodash
cp -r autodash /opt/autodash/
sed -e "s|__USER__|$OWNER|" -e "s|__RECORDS__|$RECORDS|" -e "s|__PORT__|$PORT|" -e "s|__TITLE__|$(echo "$TITLE" | tr -d '"%')|" \
    deploy/autodash.service > /etc/systemd/system/autodash.service
systemctl daemon-reload
systemctl enable --now autodash
echo "autodash is running: http://$(hostname -I | awk '{print $1}'):$PORT"
