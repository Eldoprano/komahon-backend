#!/usr/bin/env bash
# Deploys the backup drop (KomaHon "Upload from your phone") to a PocketBase
# server that already runs the login relay: it reads public_url from the
# relay's komahon-login.json. Uploads go to $PB_DIR/komahon-backups (0700).
# Touches only $PB_DIR and restarts only $PB_SERVICE.
#
#   ./deploy_backup_drop.sh            first install (refuses if the files exist)
#   ./deploy_backup_drop.sh update     replace the hook files
#   ./deploy_backup_drop.sh rollback   restore the backup the last install/update made
set -euo pipefail
cd "$(dirname "$0")"
[[ -f ../config.env ]] || { echo "copy ../config.example.env to ../config.env first" >&2; exit 1; }
# shellcheck source=/dev/null
source ../config.env
: "${SSH_HOST:?}" "${PB_DIR:?}" "${PB_SERVICE:?}" "${PB_USER:?}" "${PB_LOCAL:?}" "${PUBLIC_URL:?}"
MODE=${1:-install}
STAMP=$(date +%Y%m%d-%H%M)-backupdrop
BACKUP=$PB_DIR-backup-$STAMP.tgz
STAGE=/tmp/backup-drop-$STAMP
PARENT=$(dirname "$PB_DIR"); NAME=$(basename "$PB_DIR")

health="for i in \$(seq 1 30); do curl -fsS $PB_LOCAL/api/health >/dev/null 2>&1 && break; sleep 1; done
  curl -fsS $PB_LOCAL/api/health; echo; systemctl is-active $PB_SERVICE"

if [[ "$MODE" == rollback ]]; then
  ssh "$SSH_HOST" "set -e; last=\$(ls -1t $PB_DIR-backup-*-backupdrop.tgz | head -1); echo \"restoring \$last\"
    sudo -n systemctl stop $PB_SERVICE
    sudo -n rm -rf $PB_DIR.rollback-tmp && sudo -n mv $PB_DIR $PB_DIR.rollback-tmp
    sudo -n tar xzf \"\$last\" -C $PARENT
    sudo -n systemctl start $PB_SERVICE
    $health
    sudo -n rm -rf $PB_DIR.rollback-tmp; echo rolled back"
  exit
fi

echo "[1/5] staging files on $SSH_HOST" >&2
ssh "$SSH_HOST" "rm -rf $STAGE && mkdir -m 700 -p $STAGE"
scp -q pb_hooks/komahon_backup.js pb_hooks/komahon_backup.pb.js "$SSH_HOST:$STAGE/"

if [[ "$MODE" == install ]]; then
  echo "[2/5] checking the relay config exists and the hooks do not" >&2
  ssh "$SSH_HOST" "cd $PB_DIR
    sudo -n test -e komahon-login.json || { echo 'komahon-login.json missing: deploy the login relay first' >&2; rm -rf $STAGE; exit 1; }
    for f in pb_hooks/komahon_backup.js pb_hooks/komahon_backup.pb.js; do
    if sudo -n test -e \$f; then echo \"\$f already exists; use: $0 update\" >&2; rm -rf $STAGE; exit 1; fi; done"
else
  echo "[2/5] update" >&2
fi

echo "[3/5] stopping $PB_SERVICE and backing up $PB_DIR to $BACKUP" >&2
ssh "$SSH_HOST" "set -e; sudo -n test ! -e $BACKUP
  sudo -n systemctl stop $PB_SERVICE
  sudo -n tar czf $BACKUP --exclude=$NAME/komahon-backups -C $PARENT $NAME
  sudo -n ls -la $BACKUP"

echo "[4/5] installing" >&2
ssh "$SSH_HOST" "set -e; cd $STAGE
  sudo -n install -o $PB_USER -g $PB_USER -m 0644 komahon_backup.js komahon_backup.pb.js $PB_DIR/pb_hooks/
  sudo -n install -d -o $PB_USER -g $PB_USER -m 0700 $PB_DIR/komahon-backups
  rm -rf $STAGE"

echo "[5/5] starting $PB_SERVICE" >&2
ssh "$SSH_HOST" "set -e; sudo -n systemctl start $PB_SERVICE
  $health
  sudo -n journalctl -u $PB_SERVICE --since '-2 min' --no-pager | tail -20"
echo "check: curl -s -X POST -H 'Content-Type: application/json' -d '{}' $PUBLIC_URL/api/komahon/backup/start" >&2
