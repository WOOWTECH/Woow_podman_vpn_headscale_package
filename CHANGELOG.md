# Changelog

## Unreleased — headscale starts without DNS

- headscale 0.29.4 fetched Tailscale's DERP map from `https://controlplane.tailscale.com/derpmap/default` every time it started and exited when the fetch failed (`hscontrol/derp/derp.go` `GetDERPMap` returns the first URL error, `hscontrol/app.go` stops with "getting DERPMap"). A two-minute DNS or uplink outage at the moment headscale (re)started, for example right after a scheduled backup, therefore kept the control plane down for those two minutes while systemd restarted it every ten seconds. Existing client connections kept working; new logins and changes waited.
- The map is now read from a pinned local copy, `config/templates/headscale/derp.yaml`, rendered next to `config.yaml` and listed in `derp.paths`; `derp.urls` is empty (headscale has no option to tolerate a failed URL fetch at start). The pinned copy is Tailscale's default map field for field, written by the new `scripts/derp-map-pin.py` (`--fetch` to refresh it before a release, `--check` to compare it with the live map). Release step: run the `headscale-dns-start` workflow by hand; its `derp-map-pinned` job fails when the live map has moved on.
- Applying it: `scripts/install.sh` renders the new file and the changed `config.yaml` and restarts `headscale.service` once (a few seconds without the control plane). No image, unit, volume or secret changes.
- Tests: `tests/dryrun.local.sh` checks the rendered `derp` section and the rendered map; `.github/workflows/headscale-dns-start.yml` installs the default branch on a throwaway runner, blocks DNS for the containers and shows the exit loop, then installs this version over it and shows `/health` within seconds with DNS still blocked and the same DERP regions and nodes as before. Its `derp-map-pinned` job reads the pinned file with headscale v0.29.4's own loader (`tests/derp-map/pinned_map_test.go`, yaml.v3 into `tailcfg.DERPMap`) and requires it to equal, every field, both the JSON it was written from (`tests/fixtures/derp-map-source.json`) and the live map.

## Unreleased — an upgrade rollback points the settings page back

- `scripts/upgrade.sh`: when the install or smoke step fails and the units are rolled back, `~/.config/headscale/package-dir` is put back as well (or removed again when the previous install had none). Before, it stayed on the new checkout, so the Cockpit settings page ran the new settings engine against the old install until the previous checkout's `scripts/install.sh` was run again. New test: `tests/upgrade-rollback.sh` (stubbed podman/systemd, throwaway HOME), run by `repo-checks`.

## Unreleased — settings checks aligned with the PaaS

- `ngrok_domain` uses the PaaS domain rule (at least two labels, each 1–63 characters, at most 253, the last label not all digits).
- MagicDNS suffix (`HEADSCALE_BASE_DOMAIN`): the same rule plus the existing server-URL overlap check; the settings page refuses values that do not pass. Values the installer refused before are still refused; an installed value that only the newer rule refuses gives a warning and installs as before.

## 2026-12-27 — Settings engine 2.0.8: units are watched after a restart

- Settings engine 2.0.8 (byte-identical to Woow_cockpit `app-settings/`, SHA-256 pinned by the tests): after a settings
  change's `try-restart` reports success, the units are watched for 15 seconds; a unit that stops, fails or is
  restarted again and again by systemd in that time (new settings that make the app exit right after it starts)
  now counts as a failed run and is rolled back (2.0.7 could not see it). A run that restarts units therefore takes
  about 15 seconds longer. The settings page no longer lists units this host does not have, or oneshot jobs a
  timer runs, as "waiting for a restart". Requires a Cockpit that binds replays for engine 2.0.8
  (`BOUND_REPLAY_ENGINES`): update Cockpit first.

## 2026-12-25 — Log level: trace is no longer offered

- At `trace`, headscale 0.29.4 writes the pre-auth key a device logs in with into its log in clear text (`hscontrol/auth.go`), so the journal and the container log would hold a credential after an ordinary login. Like the PaaS service (and the HA add-on in the same round), the settings page and `scripts/install.sh` now offer `debug`, `info`, `warn` and `error` only.
- A host that stored `trace` (`HEADSCALE_LOG_LEVEL` in `~/.config/headscale/headscale.env`) keeps running: the next `scripts/install.sh` (also run by `scripts/upgrade.sh` and by every settings page apply) saves `debug` in its place, renders `level: debug` and logs one warning line. Until then the settings page shows the stored `trace` as not one of the options. `--set HEADSCALE_LOG_LEVEL=trace` is refused before anything is written, and `scripts/render-args.sh` refuses a `trace` that still reaches the render.
- Tests: `tests/test-app-settings.py` (the page refuses `trace`, a stored `trace` reads as a problem and `get` leaves the file alone) and `tests/dryrun.local.sh` (the `trace` -> `debug` mapping, the render of a stored `trace`, the render refusal).

## 2026-12-25 — Settings engine 2.0.7: ngrok token on a fresh install, failed runs roll back

- Settings engine 2.0.7 (byte-identical to Woow_cockpit `app-settings/`, SHA-256 pinned by the tests). The page could not store the ngrok Authtoken on a host where the secret did not exist yet: the engine always ran `podman secret create --replace`, which podman 4.9.3 (Ubuntu 24.04) refuses for a missing secret ("no secret data with ID", exit 125), so turning ngrok on then stopped at `install.sh`'s missing-secret check. The engine now inspects first and passes `--replace` only for an existing secret, like quadlet-lib.
- When the background run of a settings change fails (installer exit code, or a unit that does not come back after its try-restart), the engine puts the changed env keys back to their earlier values and runs the installer, or restarts the units (starting again the ones the failed restart left stopped), again with them. The page says so; a password field changed in the same save keeps its new value (the engine never reads secret values) and is named in the message. 重新套用 is not offered for a run that was rolled back.
- `tests/test-app-settings.py`: the fake podman answers like podman 4.9.3, and the secret test checks that the first create has no `--replace` and the clear (placeholder) replaces in place.

## 2026-12-09 — Cockpit settings page (app settings protocol v2)

- Adopt the shared app settings engine 2.0.1 (`scripts/lib/woow_app_settings.py`, a byte-identical copy of WOOWTECH/Woow_cockpit `app-settings/`, with the `scripts/settings.py` stub) so Cockpit's Tools → Applications → Headscale → Settings shows settings aligned with the HA add-on and the PaaS service. `config/settings.json` declares 12 settings: log level, MagicDNS, MagicDNS domain, DNS servers, node login expiry, IPv4/IPv6 prefixes, ngrok switch/mode/domain/authtoken and, under advanced, the server URL. Their checks mirror `scripts/render-args.sh`; changes that affect enrolled devices need a confirmation.
- Settings engine 2.0.2 (byte-identical to Woow_cockpit `app-settings/`, SHA-256 pinned by the tests): numbers beyond 2^53 are refused instead of failing the settings page; a podman failure shows a secret as unknown (`secret-unknown`) instead of not set, and clearing it is refused; apply checks the whole request and every env file it rewrites before the first secret is written, and a later failure says exactly what was stored (`partial`), which 重新套用 then applies; 重新套用 asks the run's confirmations again (`{"confirm": true}`). The tests' fake podman answers a missing secret with podman's own "no such secret" message.
- `scripts/install.sh` writes `~/.config/headscale/package-dir` (0600) on every run except `--dry-run`, so Cockpit finds the checkout.
- A cleared ngrok token is a random podman secret labelled `io.woowtech.placeholder=true` (the page never deletes a secret): install refuses it while ngrok is on, and backup/uninstall no longer archive it as if it were a token.
- `tests/test-app-settings.py` (run by repo-checks) pins the engine, validates the manifest with it and runs `get`/`apply`/the background run against fake systemd and podman.

## 2026-11-12 — Headplane DNS records and proxy-auth parity

- Apply the WOOWTECH/headplane `b2780eb` source changes on top of the pinned 0.7.1 ACL SSR build. DNS extra records remain editable with the main Headscale config mounted read-only; proxy-auth admins go directly to Machines instead of the account-link picker.
- Use the new `localhost/woow-headplane:0.7.1-woow2` image while retaining the previous image for rollback. Verify the upstream fix's 10 unit cases as a non-root user, isolated add/remove behavior, and the live protected entrance.
- Recheck current PaaS Gitea main, its deployed image and HA add-on source in the [alignment report](docs/ALIGNMENT-2026-11-11.md).

## 2026-11-11 — Headplane ACL SSR fix

- Rebuild the pinned Headplane 0.7.1 UI with a client hydration guard for the ACL CodeMirror editor. The upstream `.client` module resolves to an undefined server component after the first SSR request, making subsequent direct ACL requests return HTTP 500. The local build retains the upstream base image and only replaces the UI bundle.

## 2026-11-11 — ngrok discovery, TCP test mode and browser acceptance

- Resolve the live ngrok URL before Headscale starts. Support the account dev domain and the HA add-on's raw TCP test mode; verify that the running tunnel agrees with `HEADSCALE_SERVER_URL`.
- Keep the public tunnel behind the private path filter and exempt Headplane's immutable assets from the admin request rate limit, which previously returned 429 during browser navigation.
- Add live cross-host/DERP, Headplane browser and temporary ngrok TCP acceptance scripts. The TCP test restores the production HTTPS tunnel and revokes its temporary agent credential.
- Record the observed Headplane 0.7.1 ACL page's intermittent HTTP 500 and the UI features unavailable without writable config, OIDC or the optional Headplane Agent.

## 2026-11-11 — HA add-on and PaaS Headscale alignment

- Pin Headscale 0.29.4 and Headplane 0.7.1; add PaaS DNS, node expiration, database policy and runtime settings.
- Add an nginx Basic Auth entrance with Headplane proxy auth, security headers, request throttling and a private control-protocol path filter. Add a reserved-domain ngrok HTTP Quadlet that remains off by default.
- Repair missing Podman network/volumes after a reset and create the DNS extra-records file before Headscale starts.
- Extend cold backup/restore to include the entrance and its password; fix volume recreation during restore.
- Add isolated real-client registration test and [source comparison and deployment evidence](docs/ALIGNMENT-2026-11-11.md).

## Unreleased — Quadlet + systemd as the primary deployment (v1)

- Settings engine 2.0.4 candidate: refuse settings, actions and retries when systemd state cannot be confirmed, before writing settings or starting a job; pinned by SHA-256.

- Settings engine 2.0.3 candidate (Woow_cockpit commit `07c1731e0087e78274d846d540e377fc8159e379`): bound replay checks the observed run ID under the settings lock; new run IDs include random entropy. Legacy unbound replay remains available to old clients.

### Added
- `quadlet/` — `headscale.container`, `headplane.container`, `headscale.network` and three
  `.volume` units, rendered at install time from `@@TOKEN@@` placeholders whitelisted in
  `quadlet/render-vars` (decision D2).
- `config/headscale.env.example` — the per-host settings, installed to
  `~/.config/headscale/headscale.env` (mode 0600). No credential lives here.
- `config/templates/**` — the Headscale and Headplane configuration files, rendered at install
  time from the same settings under their own whitelist.
- `Containerfile` — the locally built `localhost/woow-headscale` image (decision D3), a
  digest-pinned upstream headscale binary on a digest-pinned Debian base, which supplies the
  `/bin/sh` that `HealthCmd=` needs.
- `scripts/install.sh`, `upgrade.sh` (backup → build/pull → restart → smoke → automatic
  rollback), `uninstall.sh` (`--purge` is the only way data is deleted), `backup.sh`,
  `restore.sh`, plus `common.sh`, `headscale-helpers.sh`, `render-args.sh` and
  `validate-api-key.py`.
- `scripts/lib/quadlet-lib.sh` — the shared library, vendored unmodified (decision D8).
- `tests/dryrun.sh` (the real podman 4.9.3 Quadlet generator plus `systemd-analyze --user
  verify`), `tests/dryrun.local.sh`, `tests/smoke.sh`, `tests/lint-repo.sh`,
  `tests/leaked-value-scan.py`, `tests/test-validate-api-key.py`.
- `tests/health-gate.sh` — the readiness gate under stubbed `podman`/`curl`: it passes while
  `.State.Health.Status` is stuck at `starting`, and still fails when headscale is down or answers
  `/health` with anything but 200. Wired into `.github/workflows/repo-checks.yml`.
- `tests/lock-release.sh` — vendored with the library: a script that ends normally must give the
  per-app lock back, and no script may carry a private lock-held flag or a bare `trap ... EXIT`
  after taking the lock.
- `tests/lint-scope.sh` — pins what `tests/lint-repo.sh` looks at: the secret-shape gate reads the
  preserved `archive/pre-quadlet-deployment/` tree and is fatal there (one file is exempt from the
  `hskey-` shape alone: the masked `tests/test_validate_api_key.py` fixture); the two non-secret
  heuristics (the ngrok placeholder, the D1 compose scan) skip that tree and stay fatal at the
  repository root; the value gates (literal credentials, `tests/leaked-value-scan.py`) and the
  tracked-path gate read everything.
- `.github/workflows/quadlet-ci.yml` and `.github/workflows/repo-checks.yml`.

### Changed
- The vendored `scripts/lib/quadlet-lib.sh` is **1.6.0** (`ql_unlock`, `ql_cleanup`,
  `ql_cleanup_clear`, the lock-fd and exec-resume fixes), the same copy the sibling packages
  carry, together with the shared `tests/dryrun.sh`, `tests/lock-release.sh` and
  `.github/workflows/quadlet-ci.yml`. All four are listed in `scripts/lib/quadlet-lib.manifest`
  and CI checks them with `sha256sum -c`.
- The per-app lock is taken with `ql_lock "$APP"` directly. The local `app_lock` wrapper and its
  private `WOOW_LOCK_HELD` flag are gone: the flag had no liveness check and defeated the
  library's exec-resume path when `upgrade.sh` hands off to `install.sh`. Tidy-up in
  `install.sh`, `backup.sh` and `restore.sh` is registered with `ql_cleanup` instead of
  `trap ... EXIT`, which used to replace the handler `ql_lock` arms and leave the lock directory
  behind after a clean run.
- `tests/lint-repo.sh` is aware of `archive/pre-quadlet-deployment/` (added on `main` after this
  branch forked). Its ngrok-token and D1 compose scans skip the preserved tree instead of demanding
  edits to files kept byte-identical on purpose — the same reasoning `main`'s ShellCheck
  `ignore_paths: archive` recorded. Its **secret-shape** scan does not skip it: a private key or a
  live Headscale key planted under the archive is as dangerous as one at the root, so only the one
  file that actually collides is exempt — `archive/pre-quadlet-deployment/tree/tests/`
  `test_validate_api_key.py`, a masked `hskey-api-…-***` fixture — and only from the `hskey-`
  pattern; every other shape is still fatal in that file.
  (An earlier revision of this branch excluded the whole archive from every shape gate. That lost
  real coverage relative to the deleted `.github/workflows/ci.yml`; it is corrected here and pinned
  by `tests/lint-scope.sh`.)
- `tests/lint-repo.sh` also refuses the full set of runtime secret/config paths the deleted
  `ci.yml` no-secrets job refused — `.env`, `config/headplane/cookie-secret`,
  `config/headplane/api-key`, `config/headscale/preauth-key`,
  `config/headscale/config.runtime.yaml` — alongside this deployment's `config/cookie-secret` and
  `config/api-key`.
- The D1 compose pattern is now anchored to the repository root like its `^deploy.sh$` neighbour.
- Readiness is judged by `hs_wait_ready` (`scripts/headscale-helpers.sh`) everywhere — in
  `install.sh`, `upgrade.sh`'s rollback check, `backup.sh`'s restart and `tests/smoke.sh`'s A2.
  It polls headscale's HTTP `/health` endpoint, which is the authority, and runs
  `podman healthcheck run headscale` once as corroboration (a mismatch is a warning, not a veto).
  Nothing waits passively on `.State.Health.Status` any more: on a host whose podman healthcheck
  timers never fire for Quadlet-started containers that status never leaves `starting`, so the old
  gate spent its 300 s timeout and then aborted an install of a control plane that was serving.
  `scripts/common.sh` additionally exports `QL_HEALTH_ACTIVE=1`, so the library wait that remains
  (headplane, which has no `HealthCmd=`) runs the check instead of watching it; the vendored 1.6.0
  library defaults that off and 1.7.0 defaults it on, which makes the export a no-op later.
- Both READMEs are Quadlet-first, and explain why this repository has no `migrate-legacy.sh`.
- Ports are published on `127.0.0.1` by default. The compose deployment published the control
  plane on `0.0.0.0`.
- Headplane's cookie secret and API key are podman secrets instead of files under `runtime/`.
- `docs/DEPLOYMENT-REPORT.md` is marked historical, and its truncated pre-auth key fragment is
  redacted.

### Removed
- `podman-compose.yml`, `deploy.sh`, `.env.example`, the pre-rendered `config/headscale/*` and
  `config/headplane/*`, and the compose-era `.github/workflows/ci.yml` (decision D1). The whole
  compose deployment is kept at the **`compose-final`** tag. Its `bash -n` step covered only
  `deploy.sh`, which this branch removes; its ShellCheck job is replaced by `quadlet-ci.yml`'s
  (`scripts/**/*.sh tests/*.sh` — every shell script this repository owns, the preserved tree
  excluded either way).
  Its **no-secrets** job is replaced by `tests/lint-repo.sh` plus `tests/leaked-value-scan.py` —
  but only after the fixes recorded under *Changed* above. As first written, this branch claimed
  that job was "a subset" of the new tests and that nothing was lost. **That was wrong**: the new
  linter excluded the entire archive from its shape gates while the deleted job scanned the whole
  tree with one file excluded, and it checked two of the job's five tracked runtime paths. Both
  gaps were closed — and then a **third** was found by re-checking rather than by re-asserting: the
  restored private-key pattern was anchored on `PRIVATE KEY` followed immediately by the closing
  dashes, so it still missed real PGP armor — which spells the header `BEGIN PGP PRIVATE KEY BLOCK`,
  putting the dashes after `BLOCK` — a spelling the deleted job named explicitly. Restoring
  *where* the gate scans is not the same as restoring *what* it matches. A **fourth** came with it:
  `scripts/lib/quadlet-lib.sh` and `tests/lint-repo.sh` were stripped from the file list before
  every gate as "carrying the patterns by nature" — measured, the vendored library scored zero hits
  on every gate, and an OPENSSH private key appended to it passed the linter. Both exemptions are
  gone; the one real collision (this linter's own documentation of the ngrok token name) is avoided
  by not spelling that assignment, not by exempting the file.

  Each of these is now pinned by a case in `tests/lint-scope.sh` that was **red-checked against the
  pre-fix linter** — `t_a_pgp_private_key_{inside,outside}_the_archive_is_fatal`,
  `t_a_{private,headscale}_key_in_the_vendored_lib_is_fatal`, all four failing before and passing
  after. The claim here is therefore deliberately narrow: every gate the deleted job applied is
  present and tested, over the whole tree, with no file exempt from the shape gate. Two known,
  documented holes remain rather than being papered over: the masked-key fixture
  `archive/…/tests/test_validate_api_key.py` is exempt from the `hskey` shape alone (matching what
  `main`'s own later `ci.yml` did), and `tests/leaked-value-scan.py` recognises three recorded
  values, so it detects those and not new material.
- The optional ngrok sidecar. Its free-tier URL changes on every restart, which would leave the
  rendered `server_url` stale after a unit restart. Still available at `compose-final`.
- The `woow_headscale_health.{service,timer}` fallback health scheduler. It is **not** replaced by
  podman's native healthcheck timer, which an earlier draft of this entry claimed: on at least one
  target host (openclaw) the transient `*-healthcheck.timer` never fires for a container Quadlet
  started, so `.State.Health.Status` stays `starting` for ever. What replaces the scheduler is
  `hs_wait_ready`: the HTTP `/health` probe as the authority plus an active
  `podman healthcheck run`, neither of which needs a timer. `HealthCmd=` stays on the unit — it is
  what `podman healthcheck run` and Headplane's `ExecStartPre=` execute — but nothing in this
  repository gates on the status podman records for it.
