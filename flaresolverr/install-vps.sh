#!/bin/sh
# VPS, as root, from the repository's flaresolverr/ directory:
#   sh install-vps.sh '<public key line printed by home-server/install-home.sh>'
# Does not touch Suwayomi, its server.conf or /etc/komahon/egress.nft (8191 stays allowed there).
set -eu
pub="${1:?public key line}"
here=$(cd "$(dirname "$0")" && pwd)

echo "[1/6] solver user (SSH forwarding only)"
id solver >/dev/null 2>&1 || useradd --system --home-dir /var/lib/solver --no-create-home \
  --shell /usr/sbin/nologin solver
install -d -m 755 -o root -g root /var/lib/solver /var/lib/solver/.ssh
printf '%s\n' "restrict,port-forwarding,permitlisten=\"127.0.0.1:8193\" $pub" \
  > /var/lib/solver/.ssh/authorized_keys
chmod 644 /var/lib/solver/.ssh/authorized_keys

echo "[2/6] egress rules for solver (public internet only)"
install -m 644 "$here/solver-egress.nft" /etc/komahon/solver-egress.nft
own=$(ip -4 route get 1.1.1.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
sed -i "s/SERVER_ADDRESS/$own/" /etc/komahon/solver-egress.nft
install -m 644 "$here/komahon-solver-egress.service" /etc/systemd/system/

echo "[3/6] router"
useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin flaresolverr 2>/dev/null || true
install -m 755 "$here/komahon-flaresolverr-router" /usr/local/bin/
install -m 644 "$here/komahon-flaresolverr-router.service" /etc/systemd/system/
install -m 644 "$here/flaresolverr.socket" /etc/systemd/system/    # now on 127.0.0.1:8194
systemctl daemon-reload

echo "[4/6] start"
systemctl enable --now komahon-solver-egress.service
# The old front door moves to 8194: stop the old listener first, then start the router on 8191.
systemctl stop flaresolverr.socket flaresolverr-proxy.service flaresolverr.service 2>/dev/null || true
systemctl restart flaresolverr.socket
systemctl enable --now komahon-flaresolverr-router.service
echo "[5/6] listeners"
ss -ltn | grep -E ':(8191|8193|8194)\b' || true
echo "[6/6] done"
