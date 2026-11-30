#!/bin/sh
# Start or update a KomaHon server of one's own on this machine.
#
#   ./setup.sh           first start, and every update after a `git pull`
#   ./setup.sh show      print the address and login again
#
# The first run writes .env with a generated login. Every run writes
# mangalibrary-config.json, the settings file to copy to the Kobo.
# Both hold the password; neither is tracked.
set -eu
cd "$(dirname "$0")"

say() { printf '%s\n' "$*"; }
die() { say "$*" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || die "Docker is not installed. See https://docs.docker.com/engine/install/"
docker compose version >/dev/null 2>&1 || die "This Docker has no 'docker compose'. Install the Compose plugin: https://docs.docker.com/compose/install/"
docker info >/dev/null 2>&1 || die "Docker is installed but not running, or this user may not use it (try: sudo ./setup.sh)."

random() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }

if [ ! -f .env ]; then
    umask 077
    cat > .env <<EOF
# Settings of this KomaHon server. Keep the file private: it holds passwords.
# After a change: ./setup.sh

# The login the Kobo uses (and Suwayomi's web UI on this machine).
KOMAHON_USER=komahon
KOMAHON_PASSWORD=$(random)

# The address the Kobo reaches the server at, when it is not this machine's
# address in the home network: a Tailscale name (http://machine.example.ts.net:4569)
# or a domain with HTTPS (https://komahon.example.org).
KOMAHON_URL=

# Port and interface of that address. 127.0.0.1: only a reverse proxy on
# this machine reaches it (then also set TRUST_FORWARDED=1).
KOMAHON_PORT=4569
KOMAHON_BIND=0.0.0.0
TRUST_FORWARDED=0

# Where extensions come from, as a JSON list.
EXTENSION_STORES=["https://github.com/keiyoushi/extensions/raw/repo/index.pb"]

POSTGRES_PASSWORD=$(random)
EOF
    say "Wrote .env with a new login."
fi

value() { sed -n "s/^$1=//p" .env | tail -n 1; }

address() {
    url=$(value KOMAHON_URL)
    if [ -z "$url" ]; then
        ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1)
        [ -n "$ip" ] || ip=$(hostname -I 2>/dev/null | cut -d' ' -f1)
        [ -n "$ip" ] || ip=$(ipconfig getifaddr en0 2>/dev/null || true)
        [ -n "$ip" ] || ip="THIS-MACHINES-ADDRESS"
        port=$(value KOMAHON_PORT)
        url="http://$ip:${port:-4569}"
    fi
    say "$url"
}

show() {
    url=$(address)
    file=mangalibrary-config.json
    (umask 077; cat > "$file" <<EOF
{
  "mangalibrary_config": 1,
  "_comment": "KomaHon settings for this server. Copy this file to the top folder of the Kobo and open KomaHon. More to fill in: tools/config-template.json in the KomaHon repository.",
  "suwayomi": {
    "url": "$url",
    "username": "$(value KOMAHON_USER)",
    "password": "$(value KOMAHON_PASSWORD)",
    "auth_mode": "basic",
    "avif_proxy": true
  }
}
EOF
    )
    say
    say "KomaHon server"
    say "  Address   $url"
    say "  Username  $(value KOMAHON_USER)"
    say "  Password  $(value KOMAHON_PASSWORD)"
    say
    say "On the Kobo: copy $(pwd)/$file to the top folder of the Kobo and open"
    say "KomaHon, or type the three values into Settings -> Suwayomi server."
    say "Suwayomi's web UI, from this machine only: http://127.0.0.1:$(v=$(value SUWAYOMI_PORT); say "${v:-4567}")"
}

if [ "${1:-}" = "show" ]; then show; exit 0; fi

say "Getting the images (the first time this takes about 3 GB of disk)..."
docker compose pull db suwayomi
docker compose build
say "Starting. The first start takes a few minutes: Suwayomi sets up its database and web UI."
docker compose up -d --wait --wait-timeout 900 || {
    docker compose ps
    die "The server did not come up. Look at: docker compose logs --tail 50 suwayomi gate"
}
show
