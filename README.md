# Headscale + Headplane on rootless Podman (Quadlet + systemd)

A self-hosted Tailscale control plane on a single machine: **Headscale 0.29.4** serving the VPN
and **Headplane 0.7.1** as its admin UI, installed as rootless Quadlet units managed by
`systemd --user`. Official Tailscale clients register against it unchanged.

繁體中文說明：[README_zh-TW.md](README_zh-TW.md)

2026-11-11 source comparison and live deployment: [alignment report](docs/ALIGNMENT-2026-11-11.md).

> **Docker / podman-compose users:** the compose deployment is no longer on `main`. It is kept,
> unchanged and working, at the **[`compose-final`](../../tree/compose-final)** tag:
> `git checkout compose-final`.

---

## What gets installed

| Unit | Container | Image | Published by default |
|---|---|---|---|
| `headscale.service` | `headscale` | `localhost/woow-headscale:0.29.4-r1` (built locally) | `127.0.0.1:28080` → 8080, `127.0.0.1:29090` → 9090 |
| `headplane.service` | `headplane` | `localhost/woow-headplane:0.7.1-woow2` (upstream 0.7.1 with ACL SSR, DNS records and proxy-auth fixes) | private Podman network only |
| `headscale-entrance.service` | `headscale-entrance` | `nginxinc/nginx-unprivileged:1.27-alpine` (digest-pinned) | `127.0.0.1:23000` → 3000 |
| `headscale-ngrok.service` (optional) | `headscale-ngrok` | `ngrok/ngrok:3.39.11-alpine` (digest-pinned) | no host port; public HTTPS or test-only TCP tunnel |
| `headscale-network.service` | – | – | podman network `headscale-net` |
| `headscale-data-volume.service` | – | – | volume `headscale-data` (SQLite + noise key) |
| `headscale-run-volume.service` | – | – | volume `headscale-run` (the gRPC unix socket) |
| `headplane-data-volume.service` | – | – | volume `headplane-data` |

**How the two halves are split.** Headscale *is* the VPN: it holds the node database, the noise
key and the policy, and it is the only thing a Tailscale client ever talks to. Headplane is a web
UI in front of Headscale's REST API. Stopping it does not stop Headscale, but the optional public
ngrok control path traverses an nginx entrance that depends on Headplane, so new registrations may
pause while it is stopped. They are
two units rather than one so that:

* Headplane can be restarted, upgraded or removed without touching the control plane;
* Headplane reaches Headscale over the podman network by container name
  (`http://headscale:8080`), so the API never has to be published to the host for its benefit;
* the API key Headplane authenticates with can only be minted by a **running** Headscale, so the
  install has to start one unit, create the key, then start the other. That ordering is baked into
  `scripts/install.sh`, and into `headplane.container`'s `Requires=`/`After=` plus an
  `ExecStartPre=` loop that waits for `headscale health` at boot.

## Requirements

* Ubuntu 24.04 (or anything with **podman ≥ 4.9** and systemd 255), rootless, with linger
* `git`, `curl`, `python3`, and outbound network access on the first install (it builds Headscale and the patched Headplane UI)
* No root anywhere: run every script as the account that will own the containers, never with `sudo`

## Install

```bash
git clone https://github.com/WOOWTECH/Woow_podman_vpn_headscale_package.git
cd Woow_podman_vpn_headscale_package
scripts/install.sh                 # first run writes the settings file and stops
$EDITOR ~/.config/headscale/headscale.env
scripts/install.sh                 # builds, installs, starts, smoke-tests
```

The first run creates `~/.config/headscale/headscale.env` (mode 0600) from
`config/headscale.env.example` and stops so the settings can be reviewed. `--accept-defaults`
skips that pause. `scripts/install.sh` is idempotent: a re-run with nothing changed builds nothing,
restarts nothing and keeps generated secrets.

The Headplane build uses `scripts/build-headplane.sh`: it checks the upstream
v0.7.1 commit, applies the ACL SSR and WOOWTECH/headplane b2780eb DNS/proxy-auth patches, builds the UI with a digest-pinned
Node 24 image, and layers that UI over the digest-pinned upstream Headplane image.
`--no-build` requires both local images to exist already.

Useful flags: `--set KEY=VALUE` (store a setting first), `--dry-run` (render, validate and report
without touching anything), `--rebuild`, `--no-build`, `--build-only`, `--rotate-api-key`,
`--no-start`, `--no-smoke`.

### Settings

Everything per-host lives in `~/.config/headscale/headscale.env` — `KEY=VALUE`, no quotes, and
**no `# comment` after a value**. It is never mounted into a container: `scripts/install.sh`
renders it into the unit files and into both containers' configuration at install time
(decision D2), which is why editing it means running `scripts/install.sh` again.

| Key | What it does |
|---|---|
| `WOOW_HEADSCALE_BIND` / `_PORT` | where the control plane is published (`127.0.0.1`, an address of this host, or `all`) |
| `WOOW_HEADSCALE_METRICS_BIND` / `_PORT` | the Prometheus endpoint |
| `WOOW_HEADPLANE_BIND` / `_PORT` | the password-protected admin entrance |
| `HEADSCALE_SERVER_URL` | **the URL clients dial.** The reverse proxy or port-forward in front of this host, not this container's port |
| `HEADSCALE_BASE_DOMAIN` | MagicDNS suffix. It must not be, or contain, the `HEADSCALE_SERVER_URL` host — headscale refuses to start. Format (same as HA and the PaaS): letters, digits, `-` and `.`; at least two labels of 1–63 characters; at most 253 characters; the last label is not all digits. The settings page refuses other values; an installed value that only the newer rule refuses gives a warning and is kept |
| `HEADSCALE_IPV4_PREFIX` / `_IPV6_PREFIX` | the address pools handed to nodes |
| `HEADSCALE_LOG_LEVEL` | `debug`, `info`, `warn` or `error`. `trace` is not offered (headscale then writes the pre-auth key a device logs in with into its log); the installer saves a stored `trace` as `debug`, with a warning |
| `HEADSCALE_CREATE_DEFAULT_USER` | create the headscale user `default` on the first install |
| `HEADPLANE_COOKIE_SECURE` | `true` only when something in front of Headplane terminates TLS |
| `HEADSCALE_MAGIC_DNS`, `HEADSCALE_DNS_NAMESERVERS`, `HEADSCALE_NODE_EXPIRY`, `HEADSCALE_POLICY_MODE` | PaaS-aligned DNS, node expiration and editable database policy |
| `HEADSCALE_NGROK_ENABLED`, `HEADSCALE_NGROK_MODE`, `HEADSCALE_NGROK_DOMAIN` | optional fixed/dev ngrok HTTPS or short-lived TCP test mode; the token lives in a Podman secret |

Every value is validated by `scripts/render-args.sh` **before a file is written** — a bad bind
address, a port collision, a `server_url` with a path or credentials, or a base domain that would
swallow the server URL all stop the install with nothing changed. `tests/dryrun.sh` proves each of
those rejections in CI.

#### Cockpit settings page

Cockpit's Tools → Applications → Headscale → Settings edits the common settings, aligned item by
item with the Home Assistant add-on and the PaaS service: log level, MagicDNS, the
MagicDNS domain, DNS servers, node login expiry, the IPv4/IPv6 prefixes, ngrok (switch, mode,
domain, authtoken) and, under advanced, the server URL (`HEADSCALE_SERVER_URL`).

- Set IPv4 and IPv6 prefixes before the first install. After installation the settings page
  shows both prefixes as read-only. Enrolled devices keep their addresses. Plan an address
  and routing migration separately if the prefixes need to change.
- The page runs `scripts/settings.py` as the account that owns the stack (never root). It is a stub
  for the shared settings engine `scripts/lib/woow_app_settings.py` (a byte-identical copy of
  WOOWTECH/Woow_cockpit `app-settings/`); the settings are declared in `config/settings.json`.
  `scripts/install.sh` writes `~/.config/headscale/package-dir` on every run so Cockpit finds this
  checkout.
- A save checks the values with the same rules as `scripts/render-args.sh`, writes
  `headscale.env` (0600) and re-runs `scripts/install.sh` in the background as
  `headscale-settings-apply.service`. Changes that affect enrolled devices (server URL,
  MagicDNS, the ngrok switch or domain) ask for confirmation first.
- The ngrok authtoken is the Podman secret `headscale-ngrok-authtoken` (as with
  `scripts/set-ngrok-token.sh`), passed on stdin and never shown; saving it restarts the running
  ngrok tunnel and control plane. Clearing it does not delete the secret but replaces it with a
  random placeholder labelled `io.woowtech.placeholder=true`, which install, backup and uninstall
  treat as unset (with ngrok on, the installer refuses: turn ngrok off first).
- The command line still works: `python3 -I scripts/settings.py get` prints the current values
  (secrets only as set or not set).

### Enrolling a node

```bash
# `--user` takes the user's NUMERIC id, not its name - look it up first. It is not always 1.
podman exec headscale headscale users list
podman exec headscale headscale preauthkeys create --user <ID> --reusable --expiration 24h
# on the client:
tailscale up --login-server "$HEADSCALE_SERVER_URL" --authkey <key>
```

`scripts/install.sh` prints this command with the real id already filled in.

In the **official** `tailscale/tailscale` container the login server is set through
`TS_EXTRA_ARGS=--login-server=<url>`; that image has no `TS_LOGIN_SERVER` variable and silently
registers against `controlplane.tailscale.com` instead, where a Headscale key is rejected as
"invalid key: unable to validate API key". (`TS_LOGIN_SERVER` is a WOOWTECH image variable.)

### External access

The Tailscale control protocol (TS2021) is a `POST` with a non-standard `Upgrade:` header followed
by a Noise handshake. **A Cloudflare tunnel breaks it** — it strips the header, and clients fail at
`/machine/register`. Ports are therefore published on loopback by default and a protocol-safe path
goes in front: a router port-forward to nginx / Traefik / NPM with `Upgrade` and `Connection`
passed through and `proxy_buffering off`. The details, with the tested compatibility matrix, are in
[`docs/EXTERNAL-ACCESS.md`](docs/EXTERNAL-ACCESS.md).

An optional ngrok Quadlet exposes only the control protocol through the entrance's private path
filter. Store an **agent authtoken** through `scripts/set-ngrok-token.sh` on stdin. For a reserved
HTTPS domain, set `HEADSCALE_NGROK_ENABLED=true`, `HEADSCALE_NGROK_MODE=http`,
`HEADSCALE_NGROK_DOMAIN=<domain>`, and `HEADSCALE_SERVER_URL=https://<domain>`. Leave the domain
blank to use the account's unused dev domain; the installer discovers the live HTTPS URL and
updates Headscale and Headplane before they start. `HEADSCALE_NGROK_MODE=tcp` supports temporary
raw TCP tests and discovers an `http://host:port` control URL, without TLS. On each Headscale
start the agent URL is read again; the smoke check rejects a stale or offline public URL. The
account's dev domain is stable across agent restarts, but this host's account already uses it for
another service, so production retains its reserved HTTPS domain. An ngrok platform API key cannot
be passed to `set-ngrok-token.sh`; create an agent authtoken through the ngrok API first. No token
is written to a rendered unit or settings file. The default is off. The tested endpoint and results are in
[`docs/ALIGNMENT-2026-11-11.md`](docs/ALIGNMENT-2026-11-11.md).

## Secrets

Nothing secret is stored in this repository, in `~/.config`, or in any unit file. Headplane's two
credentials are Podman secrets mounted read-only at mode 0400; the entrance password is another
Podman secret whose deterministic hash is installed as an nginx htpasswd file:

| Secret | Where it comes from | Mounted at |
|---|---|---|
| `headscale-headplane-cookie` | 32 random characters, generated by `scripts/install.sh` | `/etc/headplane/cookie-secret` |
| `headscale-headplane-api-key` | `headscale apikeys create --expiration 365d`, run by `scripts/install.sh` once the control plane is up | `/etc/headplane/api-key` |
| `headscale-entrance-password` | 32 random characters, generated on first install | hash in `/etc/nginx/auth/htpasswd` |
| `headscale-ngrok-authtoken` (optional) | `scripts/set-ngrok-token.sh` reads stdin | ngrok container environment |

To view the generated admin password on the host, run
`podman secret inspect --showsecret --format '{{.SecretData}}' headscale-entrance-password`.
The username is `admin`; Headplane itself has no direct host-published port.

The API key is checked on every install against `headscale apikeys list` and re-minted when it is
missing, revoked or within 30 days of expiry; `scripts/install.sh --rotate-api-key` forces a new one. The key never
appears in an argument list: it is captured into a shell variable and handed to the library by
variable name, and the validator reads it from stdin. `tests/smoke.sh` (check A7) asserts that
none of the three generated credentials appears in `podman inspect`, process arguments, the journal, container logs or any
tracked file.

There is **no `EnvironmentFile=`** in the main containers: every per-host value reaches them
as a rendered configuration file, so nothing sensitive can leak through `podman inspect`.

## Verify

```bash
tests/smoke.sh              # units, health, published ports, HTTP, API key, secret hygiene
tests/smoke.sh --quick      # units, health, ports and HTTP only
systemctl --user status headscale.service headplane.service
journalctl --user -u headscale.service -f
```

`podman inspect` may report `"Health": {"Status": "starting"}` for `headscale` for ever on some
hosts: podman runs a container's healthcheck from a transient `<container>-healthcheck.timer`, and
that timer does not always fire for a container Quadlet started, so the recorded status is never
updated. It says nothing about the control plane. The scripts therefore never wait on it — the
readiness gate (`hs_wait_ready`) polls `http://<bind>:<port>/health` and runs
`podman healthcheck run headscale` itself. Check it the same way:

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:28080/health   # want 200
podman healthcheck run headscale && echo "healthcheck passes"
```

## Upgrade

```bash
git pull && scripts/upgrade.sh
```

Backup → snapshot the installed units → `scripts/install.sh` (which builds and pulls the new pinned
images *before* touching a unit) → `tests/smoke.sh`. If install or smoke fails, the saved units are
put back, the Cockpit settings page is pointed at the previous checkout again
(`~/.config/headscale/package-dir`) and the stack is restarted on the previous images.

Versions are pinned in this repository and nowhere else — `quadlet/*.container`, `Containerfile`
and `scripts/common.sh` must agree, and `tests/lint-repo.sh` fails the build if they drift. Note
that Headscale migrates its SQLite schema on start and does **not** migrate back: rolling the units
back across a schema change is not enough on its own, so restore the pre-upgrade archive
(`scripts/restore.sh`) if that happens. Its path is printed at the start of every upgrade.

## Backup and restore

```bash
scripts/backup.sh                      # prints the archive path on stdout
scripts/backup.sh --include-secrets    # also stores credentials, including the entrance password
scripts/restore.sh --archive ~/.local/share/woow-backups/headscale/headscale-<stamp>.tar \
                   --confirm-restore headscale [--restore-secrets] [--restore-config]
```

Both containers are stopped for the capture, so the SQLite database (which runs with a
write-ahead log) is one consistent point in time. The archive holds the `headscale-data` and
`headplane-data` volume exports, the rendered configuration, `metadata.json` and `SHA256SUMS`;
`headscale-run` is skipped because it only carries the gRPC unix socket.

A restore verifies the archive against its own `SHA256SUMS` before touching anything, takes a
pre-restore backup while the stack is stopped, and rolls that back automatically if the restore
fails after the first destructive step. Restored nodes keep their keys and reconnect without
re-registering, as long as `HEADSCALE_SERVER_URL` still points at this host.

## Uninstall

```bash
scripts/uninstall.sh                                     # units only; all data kept
scripts/uninstall.sh --purge --confirm-purge headscale   # also volumes, network, secrets, settings
```

`--purge` is the only way this repository deletes data, and it takes a final cold backup —
including the secrets and the settings file — before it does. Deleting `headscale-data` means
every node has to be enrolled again. Images and backups are never deleted.

## Why there is no `migrate-legacy.sh`

The other sixteen WOOWTECH podman repositories ship a `scripts/migrate-legacy.sh` that adopts a
running compose deployment in place. This one deliberately does not, because **there is nothing
running to adopt**:

* on `woowtechopenclaw`, `woow_headscale.service` is **disabled and inactive**, with no `headscale`
  or `headplane` container present; its three compose volumes are orphaned;
* no other WOOWTECH host runs the podman variant of this stack at all.

Writing an adoption path would mean shipping, and asking someone to trust, a data-migration script
that has never been run against a live deployment. Instead:

* `scripts/install.sh` **refuses to start** while any compose-era unit
  (`woow_headscale.service`, `woow_headscale_health.{service,timer}`) is active, and refuses to
  take over a container named `headscale` or `headplane` that Quadlet does not manage — it prints
  the `podman rename` command rather than letting `podman run --replace` delete it;
* the Quadlet volumes (`headscale-data`, `headscale-run`, `headplane-data`) deliberately do **not**
  reuse the compose names (`woow_headscale_*`), so an install on a host that once ran the compose
  stack is a clean, side-by-side install and the old data stays untouched;
* if data ever does have to come across from a compose host, take a `podman volume export` of
  `woow_headscale_headscale-data` there and `podman volume import` it into `headscale-data` here,
  with both units stopped.

### Coming from the compose deployment

```bash
systemctl --user disable --now woow_headscale_health.timer woow_headscale_health.service woow_headscale.service
scripts/install.sh
```

The old containers, volumes and images are left alone; remove them yourself once the Quadlet stack
has soaked.

## Image and versions

`localhost/woow-headscale` is built on the host by `scripts/install.sh` from `Containerfile`
(decision D3 — there is no WOOWTECH registry image yet; publishing to GHCR through CI is future
work). The build is a two-stage copy: the headscale binary and CA bundle come from
`ghcr.io/juanfont/headscale:v0.29.4`, pinned by digest, on top of a digest-pinned
`debian:12.11-slim`. The Debian layer exists only to provide `/bin/sh`: Quadlet's `HealthCmd=`
becomes `podman run --health-cmd`, which podman runs through a shell, and the upstream ko image has
none. The headscale binary itself is the unmodified upstream build. The build context contains the
`Containerfile` and nothing else, so no file of this checkout can end up in an image layer.

Headplane is pulled from GHCR pinned by tag **and** digest. No floating tag is used anywhere
(decision D4).

The DERP relay map is Tailscale's default map, pinned in `config/templates/headscale/derp.yaml`
and read from `/etc/headscale/derp.yaml` (`derp.paths`). headscale 0.29.4 fetches every
`derp.urls` entry while it starts and exits when one fetch fails, so with the URL a DNS or
uplink outage kept the control plane down until the network came back; the local file needs no
network. The map therefore changes only with this file, so every release includes this step:
run the `headscale-dns-start` workflow by hand (workflow_dispatch); its `derp-map-pinned` job
fails when Tailscale's live map no longer equals the pinned copy, as read by headscale's own
loader. If it fails, run `scripts/derp-map-pin.py --fetch` (it rewrites the pinned file and
`tests/fixtures/derp-map-source.json`), commit both and run the workflow again.
`scripts/derp-map-pin.py --check` gives the same answer locally.

## Security notes

* Ports are published on `127.0.0.1` by default; the admin UI and the metrics endpoint should stay
  that way and be reached through a proxy or an SSH tunnel.
* `NoNewPrivileges=true` on every container.
* `/etc/headscale` and `/etc/headplane/config.yaml` are mounted **read-only**; `tests/smoke.sh`
  asserts it.
* The default database policy mode lets Headplane edit policy. The optional file policy template
  allows all node traffic; tighten it before enrolling untrusted devices.
* The metrics endpoint is unauthenticated: keep it on loopback.
* `tests/lint-repo.sh` fails the build on any credential assignment, any Headscale-key-shaped
  string, an ngrok auth token, or an inline comment after a value in the settings example.

## Layout

```
Containerfile                       the locally built headscale runtime image
quadlet/*.container|volume|network  the units, carrying @@TOKEN@@ placeholders
quadlet/render-vars                 the whitelist of tokens install.sh may substitute
config/headscale.env.example        the per-host settings, copied to ~/.config/headscale/
config/templates/**                 server, UI and entrance configuration, rendered at install time
config/templates/render-vars        the whitelist for those templates (separate on purpose)
scripts/install.sh upgrade.sh uninstall.sh backup.sh restore.sh
scripts/common.sh headscale-helpers.sh render-args.sh validate-api-key.py
scripts/lib/quadlet-lib.sh          vendored shared library (decision D8) - never edit here
tests/dryrun.sh dryrun.local.sh     the real Quadlet generator + systemd-analyze, in CI
tests/smoke.sh lint-repo.sh test-validate-api-key.py real-client.py real-peers.py
docs/EXTERNAL-ACCESS.md             how to expose the control plane without breaking TS2021
```

## Troubleshooting

| Symptom | Cause |
|---|---|
| A client registers but never connects | `HEADSCALE_SERVER_URL` is not the address the client can reach. Fix it and run `scripts/install.sh` again |
| `500` on `/machine/register` | Something in front is rewriting the HTTP upgrade — a Cloudflare tunnel does. See `docs/EXTERNAL-ACCESS.md` |
| headscale exits on start | `HEADSCALE_BASE_DOMAIN` contains the `HEADSCALE_SERVER_URL` host. The installer refuses this; a hand-edited installed config does not |
| The Headplane login bounces back to itself | `HEADPLANE_COOKIE_SECURE=true` without TLS in front |
| `headplane.service` restarts in a loop | Its API key is gone. Run `scripts/install.sh --rotate-api-key` |
| `install.sh` refuses to start | A compose-era unit is still active, or a foreign container owns the name. The message prints the exact command |

## Sibling repositories

* [`Woow_k3s_vpn_headscale_package`](https://github.com/WOOWTECH/Woow_k3s_vpn_headscale_package) — the multi-tenant Kubernetes/K3s edition
* [`Woow_ha_vpn_headscale_package`](https://github.com/WOOWTECH/Woow_ha_vpn_headscale_package) — the Home Assistant OS add-on
* [`Woow_podman_vpn_tailscale_package`](https://github.com/WOOWTECH/Woow_podman_vpn_tailscale_package) — a tailnet *node* (the client side) on the same Quadlet standard
