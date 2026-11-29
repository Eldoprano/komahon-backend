#!/usr/bin/env bash
# Deploys the tracker login relay (KomaHon "Log in with your phone") to a
# PocketBase server. Settings and the OAuth app secrets come from
# ../config.env (see ../config.example.env and the README's login/ part).
# Touches only $PB_DIR and restarts only $PB_SERVICE.
#
#   ./deploy_login_relay.sh            first install (refuses if the files exist)
#   ./deploy_login_relay.sh update     replace the hook files and the app config
#   ./deploy_login_relay.sh config     replace only komahon-login.json (client ids and
#                                      secrets); read on every request, no restart
#   ./deploy_login_relay.sh rollback   restore the backup the last install/update made
set -euo pipefail
cd "$(dirname "$0")"
[[ -f ../config.env ]] || { echo "copy ../config.example.env to ../config.env first" >&2; exit 1; }
# shellcheck source=/dev/null
source ../config.env
: "${SSH_HOST:?}" "${PB_DIR:?}" "${PB_SERVICE:?}" "${PB_USER:?}" "${PB_LOCAL:?}" "${PUBLIC_URL:?}"
MODE=${1:-install}
STAMP=$(date +%Y%m%d-%H%M)-loginrelay
BACKUP=$PB_DIR-backup-$STAMP.tgz
STAGE=/tmp/login-relay-$STAMP
PARENT=$(dirname "$PB_DIR"); NAME=$(basename "$PB_DIR")

health="for i in \$(seq 1 30); do curl -fsS $PB_LOCAL/api/health >/dev/null 2>&1 && break; sleep 1; done
  curl -fsS $PB_LOCAL/api/health; echo; systemctl is-active $PB_SERVICE"

if [[ "$MODE" == rollback ]]; then
  ssh "$SSH_HOST" "set -e; last=\$(ls -1t $PB_DIR-backup-*-loginrelay.tgz | head -1); echo \"restoring \$last\"
    sudo -n systemctl stop $PB_SERVICE
    sudo -n rm -rf $PB_DIR.rollback-tmp && sudo -n mv $PB_DIR $PB_DIR.rollback-tmp
    sudo -n tar xzf \"\$last\" -C $PARENT
    sudo -n systemctl start $PB_SERVICE
    $health
    sudo -n rm -rf $PB_DIR.rollback-tmp; echo rolled back"
  exit
fi

# komahon-login.json from config.env, written with owner-only permissions and
# never printed. Providers without a client id stay off ("not set up").
umask 077
CFG=$(mktemp)
trap 'rm -f "$CFG"' EXIT
PUBLIC_URL=$PUBLIC_URL \
ANILIST_CLIENT_ID=${ANILIST_CLIENT_ID:-} ANILIST_CLIENT_SECRET=${ANILIST_CLIENT_SECRET:-} \
MAL_CLIENT_ID=${MAL_CLIENT_ID:-} MAL_CLIENT_SECRET=${MAL_CLIENT_SECRET:-} \
SHIKIMORI_CLIENT_ID=${SHIKIMORI_CLIENT_ID:-} SHIKIMORI_CLIENT_SECRET=${SHIKIMORI_CLIENT_SECRET:-} \
SHIKIMORI_APP_NAME=${SHIKIMORI_APP_NAME:-} \
BANGUMI_CLIENT_ID=${BANGUMI_CLIENT_ID:-} BANGUMI_CLIENT_SECRET=${BANGUMI_CLIENT_SECRET:-} \
KITSU_PHONE_LOGIN=${KITSU_PHONE_LOGIN:-} MANGAUPDATES_PHONE_LOGIN=${MANGAUPDATES_PHONE_LOGIN:-} \
python3 - "$CFG" <<'EOF'
import json, os, sys
env = lambda k: os.environ.get(k, "").strip()
cfg = {"public_url": env("PUBLIC_URL").rstrip("/")}
for p in ("anilist", "mal", "shikimori", "bangumi"):
    cid, secret = env(p.upper() + "_CLIENT_ID"), env(p.upper() + "_CLIENT_SECRET")
    if not cid:
        continue
    if p != "mal" and not secret:
        sys.exit(p.upper() + "_CLIENT_SECRET is empty (the server exchanges the code with it)")
    cfg[p] = {"client_id": cid, "client_secret": secret}
if "shikimori" in cfg:
    cfg["shikimori"]["app_name"] = env("SHIKIMORI_APP_NAME") or "KomaHon"
for p in ("kitsu", "mangaupdates"):
    if env(p.upper() + "_PHONE_LOGIN").lower() in ("1", "yes", "true"):
        cfg[p] = {"enabled": True}
if not cfg["public_url"].startswith("https://"):
    sys.exit("PUBLIC_URL must start with https://")
open(sys.argv[1], "w").write(json.dumps(cfg, indent=2))
on = [p for p in ("anilist", "mal", "shikimori", "bangumi", "kitsu", "mangaupdates") if p in cfg]
print("login relay config: " + (", ".join(on) or "no tracker set up"), file=sys.stderr)
EOF

echo "[1/5] staging files on $SSH_HOST" >&2
ssh "$SSH_HOST" "rm -rf $STAGE && mkdir -m 700 -p $STAGE"
scp -q pb_hooks/komahon_login.js pb_hooks/komahon_login.pb.js "$SSH_HOST:$STAGE/"
scp -q "$CFG" "$SSH_HOST:$STAGE/komahon-login.json"

if [[ "$MODE" == config ]]; then
  ssh "$SSH_HOST" "set -e; sudo -n install -o $PB_USER -g $PB_USER -m 0600 $STAGE/komahon-login.json $PB_DIR/komahon-login.json
    rm -rf $STAGE; echo config installed"
  exit
fi

if [[ "$MODE" == install ]]; then
  echo "[2/5] checking none of the files exist yet" >&2
  ssh "$SSH_HOST" "cd $PB_DIR; for f in pb_hooks/komahon_login.js pb_hooks/komahon_login.pb.js komahon-login.json; do
    if sudo -n test -e \$f; then echo \"\$f already exists; use: $0 update\" >&2; rm -rf $STAGE; exit 1; fi; done"
else
  echo "[2/5] update" >&2
fi

echo "[3/5] stopping $PB_SERVICE and backing up $PB_DIR to $BACKUP" >&2
ssh "$SSH_HOST" "set -e; sudo -n test ! -e $BACKUP
  sudo -n systemctl stop $PB_SERVICE
  sudo -n tar czf $BACKUP -C $PARENT $NAME
  sudo -n ls -la $BACKUP"

echo "[4/5] installing" >&2
ssh "$SSH_HOST" "set -e; cd $STAGE
  sudo -n install -o $PB_USER -g $PB_USER -m 0644 komahon_login.js komahon_login.pb.js $PB_DIR/pb_hooks/
  sudo -n install -o $PB_USER -g $PB_USER -m 0600 komahon-login.json $PB_DIR/komahon-login.json
  rm -rf $STAGE"

echo "[5/5] starting $PB_SERVICE" >&2
ssh "$SSH_HOST" "set -e; sudo -n systemctl start $PB_SERVICE
  $health
  sudo -n journalctl -u $PB_SERVICE --since '-2 min' --no-pager | tail -20"
echo "check: curl -s -X POST -H 'Content-Type: application/json' -d '{\"provider\":\"anilist\"}' $PUBLIC_URL/api/komahon/login/start" >&2
