#!/usr/bin/env bash
# tests/upgrade-rollback.sh: when scripts/upgrade.sh rolls back after a failed step, the Cockpit
# settings page must point at the checkout the stack runs again.
#
#   tests/upgrade-rollback.sh
#
# scripts/install.sh writes ~/.config/headscale/package-dir (the checkout the Cockpit settings
# page runs scripts/settings.py from) early in every run. An upgrade from a NEW checkout whose
# install or smoke step fails used to put the old units back but leave that pointer on the new
# checkout, so the page ran the new settings engine against the old install until someone ran
# the old installer again.
#
# Nothing here touches podman, systemd or the network: podman, systemctl and curl are stubs on
# PATH, HOME is a throwaway directory, and the "new checkout" is a copy of this repo whose
# scripts/install.sh and tests/smoke.sh are stand-ins. What runs is the real scripts/upgrade.sh.
# shellcheck source-path=SCRIPTDIR
set -uo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)

WORK=$(mktemp -d) || exit 1
trap 'rm -rf -- "$WORK"' EXIT
mkdir -p "$WORK/bin" "$WORK/gen"

# ---- stubs --------------------------------------------------------------------------------------
cat >"$WORK/bin/podman" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  --version) echo 'podman version 4.9.3' ;;
  inspect) printf 'running|hc|healthy|2026-12-30T00:00:00Z' ;;
  *) exit 0 ;;
esac
STUB
cat >"$WORK/bin/systemctl" <<'STUB'
#!/usr/bin/env bash
exit 0
STUB
cat >"$WORK/bin/curl" <<'STUB'
#!/usr/bin/env bash
printf '200'
STUB
printf '#!/bin/sh\nexit 0\n' >"$WORK/gen/quadlet"
cp "$WORK/gen/quadlet" "$WORK/gen/podman-user-generator"
chmod +x "$WORK/bin/podman" "$WORK/bin/systemctl" "$WORK/bin/curl" "$WORK/gen/quadlet" "$WORK/gen/podman-user-generator"

fails=0
pass() { printf 'ok   %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*"; fails=$((fails + 1)); }

# run_case <name> <install exit> <smoke exit> <previous pointer: path | none>
#   sets RC, OUT, H (the throwaway HOME), OLD and NEW (the two checkouts)
run_case() {
  local name=$1 install_rc=$2 smoke_rc=$3 prev=$4 unit
  H=$WORK/$name/home OLD=$WORK/$name/old NEW=$WORK/$name/new
  mkdir -p "$H/.config/headscale" "$H/.config/containers/systemd" "$H/.local/state/woow-quadlet/headscale" "$OLD"
  # the new checkout: this repo, with recorders for the installer and the smoke test
  mkdir -p "$NEW"
  cp -a "$REPO/scripts" "$REPO/config" "$REPO/tests" "$NEW/"
  # like the real install.sh: register this checkout for Cockpit, then fail (or not) later on
  cat >"$NEW/scripts/install.sh" <<STUB
#!/usr/bin/env bash
REPO=\$(cd "\$(dirname "\${BASH_SOURCE[0]}")/.." && pwd -P)
printf '%s\n' "\$REPO" >"\$HOME/.config/headscale/package-dir"
printf 'new unit\n' >"\$HOME/.config/containers/systemd/headscale.container"
exit $install_rc
STUB
  # shellcheck disable=SC2016 # $1 is the stub's own argument, expanded when it runs
  printf '#!/usr/bin/env bash\n[[ ${1:-} == --quick ]] && exit 0\nexit %s\n' "$smoke_rc" >"$NEW/tests/smoke.sh"
  chmod +x "$NEW/scripts/install.sh" "$NEW/tests/smoke.sh"
  # the installed stack the upgrade starts from
  (umask 077 && cp "$REPO/config/headscale.env.example" "$H/.config/headscale/headscale.env")
  unit=$H/.config/containers/systemd/headscale.container
  printf 'old unit\n' >"$unit"
  printf '%s  %s\n' "$(sha256sum <"$unit" | cut -d' ' -f1)" "$unit" >"$H/.local/state/woow-quadlet/headscale/manifest"
  if [[ $prev != none ]]; then printf '%s\n' "$prev" >"$H/.config/headscale/package-dir"; fi
  OUT=$(env HOME="$H" PATH="$WORK/bin:$PATH" XDG_RUNTIME_DIR="$WORK/$name" \
    QL_QUADLET_BIN="$WORK/gen/quadlet" QL_USER_GENERATOR="$WORK/gen/podman-user-generator" \
    QL_SD_PRIVATE="$WORK/missing-socket" QL_LINGER_DIR="$WORK/linger" QL_POLL_INTERVAL=1 QL_HTTP_TIMEOUT=1 \
    "$NEW/scripts/upgrade.sh" --no-backup 2>&1)
  RC=$?
}
pointer() { cat "$H/.config/headscale/package-dir" 2>/dev/null || printf '<none>'; }
unit_text() { cat "$H/.config/containers/systemd/headscale.container"; }

# ---- 1. the install step fails: units AND the settings-page pointer go back ---------------------
run_case install-fails 1 0 "$WORK/install-fails/old"
if ((RC != 0)) && grep -q 'rolled back' <<<"$OUT"; then pass "1 a failed install makes upgrade.sh roll back"; else
  fail "1 a failed install makes upgrade.sh roll back (rc=$RC)"; printf '%s\n' "$OUT" | tail -n 15; fi
if [[ $(unit_text) == 'old unit' ]]; then pass "1 the previous unit is back"; else fail "1 the previous unit is back (got: $(unit_text))"; fi
if [[ $(pointer) == "$OLD" ]]; then pass "1 package-dir points at the previous checkout again"; else
  fail "1 package-dir points at the previous checkout again (got: $(pointer), want: $OLD)"; fi

# ---- 2. the smoke test fails after a good install: same ----------------------------------------
run_case smoke-fails 0 1 "$WORK/smoke-fails/old"
if ((RC != 0)) && [[ $(pointer) == "$OLD" ]]; then pass "2 a failed smoke test also puts package-dir back"; else
  fail "2 a failed smoke test also puts package-dir back (rc=$RC, got: $(pointer), want: $OLD)"; fi

# ---- 3. an install that predates package-dir: the rollback leaves no pointer behind -------------
run_case no-pointer 1 0 none
if ((RC != 0)) && [[ $(pointer) == '<none>' ]]; then pass "3 no pointer before the upgrade, none after the rollback"; else
  fail "3 no pointer before the upgrade, none after the rollback (rc=$RC, got: $(pointer))"; fi

# ---- 4. a successful upgrade keeps the new pointer ----------------------------------------------
run_case success 0 0 "$WORK/success/old"
if ((RC == 0)) && [[ $(pointer) == "$NEW" ]]; then pass "4 a successful upgrade leaves package-dir on the new checkout"; else
  fail "4 a successful upgrade leaves package-dir on the new checkout (rc=$RC, got: $(pointer))"; printf '%s\n' "$OUT" | tail -n 15; fi

printf '%s failed\n' "$fails"
((fails == 0))
