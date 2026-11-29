#!/usr/bin/env bash
# Deploys the device-log endpoint (KomaHon "Send logs") to a PocketBase server.
# Settings come from ../config.env (see ../config.example.env). Touches only
# $PB_DIR and restarts only $PB_SERVICE.
#
#   ./deploy_device_logs.sh            first install (refuses if the files exist)
#   ./deploy_device_logs.sh update     replace the hook files, add new migrations
#                                      (refuses if an applied migration differs)
#   ./deploy_device_logs.sh rollback   restore the backup the last run made
set -euo pipefail
cd "$(dirname "$0")"
[[ -f ../config.env ]] || { echo "copy ../config.example.env to ../config.env first" >&2; exit 1; }
# shellcheck source=/dev/null
source ../config.env
: "${SSH_HOST:?}" "${PB_DIR:?}" "${PB_SERVICE:?}" "${PB_USER:?}" "${PB_LOCAL:?}"
MODE=${1:-install}
STAMP=$(date +%Y%m%d-%H%M)-devicelogs
BACKUP=$PB_DIR-backup-$STAMP.tgz
STAGE=/tmp/device-logs-$STAMP
PARENT=$(dirname "$PB_DIR"); NAME=$(basename "$PB_DIR")

health="for i in \$(seq 1 30); do curl -fsS $PB_LOCAL/api/health >/dev/null 2>&1 && break; sleep 1; done
  curl -fsS $PB_LOCAL/api/health; echo; systemctl is-active $PB_SERVICE"

if [[ "$MODE" == rollback ]]; then
  ssh "$SSH_HOST" "set -e; last=\$(ls -1t $PB_DIR-backup-*-devicelogs.tgz | head -1); echo \"restoring \$last\"
    sudo -n systemctl stop $PB_SERVICE
    sudo -n rm -rf $PB_DIR.rollback-tmp && sudo -n mv $PB_DIR $PB_DIR.rollback-tmp
    sudo -n tar xzf \"\$last\" -C $PARENT
    sudo -n systemctl start $PB_SERVICE
    $health
    sudo -n rm -rf $PB_DIR.rollback-tmp; echo rolled back"
  exit
fi

echo "[1/5] staging files on $SSH_HOST" >&2
ssh "$SSH_HOST" "rm -rf $STAGE && mkdir -p $STAGE"
scp -q pb_hooks/hub_logs.js pb_hooks/hub_logs.pb.js pb_migrations/*.js "$SSH_HOST:$STAGE/"

if [[ "$MODE" == install ]]; then
  echo "[2/5] checking none of the files exist yet" >&2
  ssh "$SSH_HOST" "cd $PB_DIR; for f in pb_hooks/hub_logs.js pb_hooks/hub_logs.pb.js pb_migrations/1790400000_device_logs.js; do
    if sudo -n test -e \$f; then echo \"\$f already exists; use: $0 update\" >&2; exit 1; fi; done"
else
  echo "[2/5] update: checking applied migrations are unchanged" >&2
  ssh "$SSH_HOST" "cd $STAGE; for f in [0-9]*_*.js; do
    if sudo -n test -e $PB_DIR/pb_migrations/\$f && ! sudo -n cmp -s \$f $PB_DIR/pb_migrations/\$f; then
      echo \"\$f differs from the applied one; add a new migration instead\" >&2; exit 1; fi; done"
fi

echo "[3/5] stopping $PB_SERVICE and backing up $PB_DIR to $BACKUP" >&2
ssh "$SSH_HOST" "set -e; sudo -n test ! -e $BACKUP
  sudo -n systemctl stop $PB_SERVICE
  sudo -n tar czf $BACKUP -C $PARENT $NAME
  sudo -n ls -la $BACKUP"

echo "[4/5] installing" >&2
ssh "$SSH_HOST" "set -e; cd $STAGE
  sudo -n install -o $PB_USER -g $PB_USER -m 0644 hub_logs.js hub_logs.pb.js $PB_DIR/pb_hooks/
  sudo -n install -o $PB_USER -g $PB_USER -m 0644 [0-9]*_*.js $PB_DIR/pb_migrations/
  rm -rf $STAGE"

echo "[5/5] starting $PB_SERVICE (runs new migrations)" >&2
ssh "$SSH_HOST" "set -e; sudo -n systemctl start $PB_SERVICE
  $health
  sudo -n journalctl -u $PB_SERVICE --since '-2 min' --no-pager | tail -20"
