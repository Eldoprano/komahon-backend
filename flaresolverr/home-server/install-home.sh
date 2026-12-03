#!/bin/sh
# Home server (Debian + Docker), as root:
#   SOLVER_VPS_HOST=<vps address> [SOLVER_VPS_PORT=22] sh install-home.sh
# Prints the public key to authorize on the VPS (see ../install-vps.sh) and the VPS host
# key fingerprint to compare with the one the VPS shows.
set -eu
: "${SOLVER_VPS_HOST:?set SOLVER_VPS_HOST}"
SOLVER_VPS_PORT="${SOLVER_VPS_PORT:-22}"
IMAGE="${FLARESOLVERR_IMAGE:-ghcr.io/flaresolverr/flaresolverr:v3.5.2}"
here=$(cd "$(dirname "$0")" && pwd)
etc=/etc/komahon-solver

echo "[1/5] config and key"
install -d -m 755 $etc
install -d -m 700 -o 10001 -g 10001 $etc/ssh
if [ ! -f $etc/ssh/id_ed25519 ]; then
  ssh-keygen -q -t ed25519 -N '' -C komahon-solver -f $etc/ssh/id_ed25519
fi
chown 10001:10001 $etc/ssh/id_ed25519 $etc/ssh/id_ed25519.pub
chmod 600 $etc/ssh/id_ed25519
ssh-keyscan -p "$SOLVER_VPS_PORT" -t ed25519 "$SOLVER_VPS_HOST" 2>/dev/null > $etc/ssh/known_hosts
chown 10001:10001 $etc/ssh/known_hosts
cat > $etc/solver.env <<ENV
SOLVER_VPS_HOST=$SOLVER_VPS_HOST
SOLVER_VPS_PORT=$SOLVER_VPS_PORT
FLARESOLVERR_IMAGE=$IMAGE
ENV
chmod 600 $etc/solver.env

echo "[2/5] images"
docker pull "$IMAGE"
docker build -q -t komahon-solver-tunnel:local -f "$here/Dockerfile.tunnel" "$here"

echo "[3/5] units"
install -m 644 "$here"/komahon-solver-flaresolverr.service "$here"/komahon-solver-tunnel.service /etc/systemd/system/
systemctl daemon-reload

echo "[4/5] start"
systemctl enable --now komahon-solver-flaresolverr.service komahon-solver-tunnel.service

echo "[5/5] to authorize on the VPS (public key) and to compare (VPS host key):"
cat $etc/ssh/id_ed25519.pub
ssh-keygen -lf $etc/ssh/known_hosts
