#!/usr/bin/env bash
# scripts/upgrade.sh: move the Woow Headscale stack to the versions pinned in this checkout,
# with an automatic rollback of the units when the upgrade fails.
#
#   git pull && scripts/upgrade.sh [--no-backup] [--rebuild]
#
#   --no-backup  skip the pre-upgrade archive. Only for a stack with nothing worth keeping:
#                the Headscale database holds every node's registration.
#   --rebuild    build localhost/woow-headscale again even when the tag already exists
#
# Steps: backup -> snapshot the installed units -> scripts/install.sh (which builds and pulls
# the new pinned images before it touches a unit) -> tests/smoke.sh. When install or smoke
# fails, the saved units are put back, the Cockpit settings page is pointed at the previous
# checkout again (~/.config/headscale/package-dir, which install.sh rewrites early in its run) and
# the stack is restarted on the previous images.
#
# Headscale migrates its SQLite schema on start and does not migrate back, so a rollback of
# the units across a schema change is not enough by itself: restore the pre-upgrade archive
# with scripts/restore.sh. The archive path is printed at the start of every run.
# shellcheck source-path=SCRIPTDIR
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
# shellcheck source=lib/quadlet-lib.sh
. "$REPO/scripts/lib/quadlet-lib.sh"
# shellcheck source=common.sh
. "$REPO/scripts/common.sh"
# shellcheck source=headscale-helpers.sh
. "$REPO/scripts/headscale-helpers.sh"

no_backup=0 rebuild=()
while (($#)); do
  case $1 in
    --no-backup) no_backup=1 ;;
    --rebuild) rebuild=(--rebuild) ;;
    -h | --help) sed -n '2,19p' "$0"; exit 0 ;;
    *) ql_die "unknown option $1 (see --help)" ;;
  esac
  shift
done
ql_preflight "$PODMAN_MIN"
[[ -f $ENV_FILE ]] || ql_die "$ENV_FILE does not exist: run scripts/install.sh first"
ql_lock "$APP"

snap=$(app_new_backup_dir upgrade)
data=''
if ((no_backup == 0)); then
  data=$("$REPO/scripts/backup.sh" --include-secrets) || ql_die "backup failed; nothing was changed"
  ql_info "pre-upgrade backup: $data"
fi
app_snapshot "$snap/units"
# install.sh points the Cockpit settings page at this checkout before anything can fail; keep the
# previous pointer so a rollback does not leave the page running this checkout's engine against the
# previous install. No file = an install from before package-dir existed.
pointer=$HOME/.config/$APP/package-dir
if [[ -f $pointer ]]; then
  cp -p -- "$pointer" "$snap/package-dir" || ql_die "cannot save $pointer; nothing was changed"
fi
podman inspect --format '{{.Name}} {{.ImageName}} {{.Image}}' headscale headplane >"$snap/images.txt" 2>/dev/null || true

if "$REPO/scripts/install.sh" --accept-defaults --no-smoke "${rebuild[@]}" && "$REPO/tests/smoke.sh"; then
  ql_info "upgrade complete (unit snapshot: $snap)"
  exit 0
fi

ql_warn "upgrade failed; rolling back to the units saved in $snap/units"
if [[ -f $snap/package-dir ]]; then
  { cp -p -- "$snap/package-dir" "$pointer.tmp" && mv -f -- "$pointer.tmp" "$pointer"; } \
    || ql_warn "cannot put $pointer back; run the previous checkout's scripts/install.sh to point the Cockpit settings page at it"
else
  rm -f -- "$pointer"
fi
app_snapshot_restore "$snap/units" \
  || ql_die "rollback failed: no usable snapshot. Inspect $snap and journalctl --user -u headscale.service"
systemctl --user restart headscale.service headplane.service headscale-entrance.service || true
if [[ -f $HOME/.config/containers/systemd/headscale-ngrok.container ]]; then
  systemctl --user restart headscale-ngrok.service || true
fi
if hs_wait_ready 300 headscale.service && "$REPO/tests/smoke.sh" --quick; then
  ql_die "upgrade failed and was rolled back; the previous version is running again"
fi
ql_die "upgrade failed and the rollback is unhealthy too. Restore the data with:
  scripts/restore.sh --archive ${data:-<no backup was taken>} --confirm-restore $APP --restore-secrets"
