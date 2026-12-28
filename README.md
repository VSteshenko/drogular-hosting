# drogular-hosting

## 0.6.0 · Linux server deployment

Run Drogular Website alone or host multiple applications behind one
Nginx instance. Each site has its own Docker network and resource limits.
Only Nginx publishes ports. The default bindings use IPv4 loopback. The multi-site stack
uses self-signed HTTPS certificates for local testing. See the 0.7
[server ingress guide](docs/server-ingress.md) for opt-in publication.
The [0.7.0 candidate notes](releases/v0.7.0.md) describe the checks required
before switching public traffic.

See the [changelog](CHANGELOG.md) for release notes. The source archive
contains the hosting configuration and tests. Website source, container
images and TLS keys are separate.

### Getting started

Install GNU Make, Docker Engine, Docker Compose with support for `--wait`,
and curl. Run commands from the hosting repository root.

For a local build, install Git and Docker Buildx. Check out the Website
repository in `../drogular-website` or set `WEBSITE_DIR` to its path. The
checkout must contain the commit in [website.lock](website.lock). A build
requires network access. Skip the build if the tagged image is already loaded.

```sh
make build-website
make validate
make up
curl -fsS http://127.0.0.1:8090/healthz
curl -fsS http://127.0.0.1:8090/ | grep '<title>'
```

Open [Drogular Website](http://127.0.0.1:8090/). The `/healthz` endpoint
checks Nginx only. Compose waits for the application's internal
`/health/ready` check before starting Nginx. The proxy returns 404 for
`/health` and `/__drogular` and their subpaths.

### Linux server readiness

Run from the hosting checkout on the intended host with GNU Make and
Python 3.9+ already installed. No Website checkout or Python packages
are needed. See the [operator guide](docs/operations.md), the
[release checklist](docs/0.6.0.md) and [release notes](releases/v0.6.0.md).

```sh
make server-check
make test-server
```

The first command prints a JSON object with a boolean `ready` and a
`checks` object. Each entry has a `status` (pass, warn or fail), observed
`value` and suggested `action`. Any failure produces a nonzero exit.
Warnings alone allow success. Make diagnostics go to stderr. For scripts
without Make, `python3 -B scripts/server.py` returns 0 or 1 directly.
The second command runs isolated tests without Docker.

- Use a Linux ARM64 or AMD64 host with a matching Docker Engine.
  Release v0.5.0 supports ARM64 only. Run as the intended operator with
  access to a local Docker Unix socket. A remote Docker context cannot validate this host.
  macOS development still works and reports an unsupported server OS.
- The check queries systemd (degraded is a warning), tests OpenSSL
  `req -addext` support and checks Compose `up --wait`. It renders the
  multi-site proxy configuration in memory to verify `!reset` and
  `!override` behavior.
- The initial planning thresholds are 2048 MiB available RAM (1408 MiB
  of default container limits plus headroom) and 5120 MiB free on the
  checkout filesystem (room for images, updates and snapshots). Lower
  values block readiness. Unknown capacity produces a warning. CPU count
  is informational. Check separate Docker and data filesystems manually.
- The probe checks Docker port mappings and briefly tries to bind IPv4
  loopback TCP ports 80 and 443 without listening. When privileged binds
  are denied it checks Linux IPv4 listeners in `/proc/net/tcp`. The
  expected `drogular-hosting-multi` Nginx mappings count as `managed`.
  Use `make monitor` separately to verify a running stack's health.

The probe uses no sudo, installs nothing, pulls no images and starts no
services. It leaves project files and containers unchanged. A passing
result describes the host at the time of the check. It does not test
registry credentials or install a release.

### Persistent server directories

The default `LAYOUT=local` keeps the existing macOS workflow. Single-site
commands, `ENV=production` and local builds keep their original paths.
Use `LAYOUT=server` on **each** multi-site command to select the server
catalog, generated configuration, TLS, updates, monitoring and backups.
A missing server layout stops the command before it can use local files.

Preview and try the layout on macOS or Linux under a private staging root.
The following commands need no Docker daemon and leave the checkout alone.

```sh
root=$(mktemp -d)
make server-layout SERVER_ROOT="$root"
make server-init SERVER_ROOT="$root"
make site-list LAYOUT=server SERVER_ROOT="$root"
make multi-config LAYOUT=server SERVER_ROOT="$root"
snapshot=$(make -s backup LAYOUT=server SERVER_ROOT="$root")
make restore-plan LAYOUT=server SERVER_ROOT="$root" BACKUP="$snapshot"
```

`server-layout` prints a JSON plan without writing files. `server-init`
always targets the server tree. The default `SERVER_ROOT=/` selects the
Linux paths below. Use an absolute, trusted prefix without `..` for staging.
Keep using the same prefix for subsequent commands. Switching prefixes
does not create another Compose project.

| Purpose | Local default | Server default |
| --- | --- | --- |
| Release storage | Hosting checkout | `/opt/drogular-hosting/releases/` |
| Site catalog | `sites/` | `/etc/drogular-hosting/sites/` |
| Compose overrides | Shell environment | `/etc/drogular-hosting/hosting.env` and shell |
| Generated Compose, hosts, Nginx and TLS | `.multisite/` | `/var/lib/drogular-hosting/` |
| Pins and update lock | `.multisite/deployments/` | `/var/lib/drogular-hosting/deployments/` |
| SQLite history and writer lock | `.multisite/monitor/` | `/var/lib/drogular-hosting/monitoring/` |
| Snapshots and restore originals | `backups/` | `/var/lib/drogular-hosting/backups/` |

On Linux, provision the three application directories under `/opt`,
`/etc` and `/var/lib` for the intended operator with mode 0700. Run
`make server-init` as that operator. The initializer creates missing
directories, an empty private `hosting.env` and a validated copy of the
checkout's site JSON files only when the server catalog directory is
absent. Review the source catalog before first use. A rerun preserves
existing files, including edits and deliberate site removals. It does
not migrate local pins, TLS, databases or snapshots. The configuration
and state roots stay private. Nginx needs read access to its specific
mounts inside the state root.

Compose reads `.env.production.example` followed by `hosting.env`.
Exported shell values take precedence. Keep credentials out of both
the catalog and generated files. Store [site secrets](#site-secrets) under
`/etc/drogular-hosting/secrets`. The volumes directory is reserved for later work.
After bootstrap, server-mode Compose commands use the files under
`/opt/drogular-hosting/current`. Run Make from the tooling checkout.
Older releases such as v0.5.0 do not include the bootstrap commands.

With application images available, use `make multi-up LAYOUT=server`,
`make monitor LAYOUT=server` and `make multi-down LAYOUT=server`.
The server project is `drogular-hosting-server`. It shares loopback ports
80 and 443 with the local project, so start only one stack at a time.
Use `make server-check LAYOUT=server` to recognize this project's proxy.
Examples below use the local paths unless indicated otherwise.

### First installation from GitHub Releases

Use the current tooling checkout with a matching `website.lock`, GNU
Make, Python 3.9+, curl, OpenSSL and a local Linux ARM64 or AMD64 Docker Engine
with Compose. Run on a trusted Linux systemd host as the operator who
owns the private directories described above. Keep ports 80 and 443
free. The server commands select the server layout automatically. Set
the same absolute `SERVER_ROOT` on all commands if staging outside `/`.
The commands below use the [published v0.6.0 release](https://github.com/VSteshenko/drogular-hosting/releases/tag/v0.6.0).

```sh
make server-plan VERSION=v0.6.0
make server-up VERSION=v0.6.0
make server-status
```

1. **Plan.** Download the three release assets into temporary storage.
   Verify the archive SHA-256, Git archive commit, stable version,
   Website lock, platform and both pinned GHCR repositories. Check host
   readiness, the site catalog, deployment pins and existing containers.
   Inspect the JSON `ready`, `blockers`, `sites` and `release.images`.
   Planning leaves the server tree and Docker state untouched. It does
   not test GHCR pull permissions. Invalid inputs fail on stderr.
2. **Install.** Repeat the checks, pull both images by digest and verify
   their architecture and Website revision. Initialize missing paths and
   seed an absent catalog from the archive. Keep existing site definitions.
   Bootstrap accepts Website and Mini Store targets. Conflicting pins,
   rejected digests, a pre-existing Compose project or another installed
   version block the first installation. No application build is needed.
3. **Activate.** Under the deployment lock, install the source tree into
   `/opt/drogular-hosting/releases/v0.6.0`, write missing site pins and
   generate routes and TLS. Validate Compose and Nginx, start the services
   and check health, running image references and HTTPS. Success records
   the release in `/var/lib/drogular-hosting/bootstrap.json` and creates
   the relative `current` symlink. An identical rerun verifies the running
   stack without replacing containers, pins or certificates.
4. **Inspect.** `server-status` uses installed metadata and local Docker
   without downloading a release. JSON includes `installed`, `healthy`,
   the project, version, commit and per-service health. Running healthy
   services include container IDs and image references. An absent or
   unhealthy installation returns a nonzero exit code.

For trusted local assets, pass `RELEASE_DIR=/absolute/path` to both plan
and up. That directory must contain `release.json`,
`drogular-hosting-v0.6.0.tar.gz` and `drogular-hosting-v0.6.0.tar.gz.sha256`
for this example. The checksum detects corruption. It cannot authenticate
the publisher. Only install releases from trusted sources. Docker still
needs registry access. Authenticate to GHCR if the packages require it.

**Recovery.** Pause other deployment and configuration changes while
bootstrapping. Failed pulls leave the previous configuration untouched.
On a failed first start the installer attempts to remove its new Compose
stack and restore generated files and pins. Initialized directories, the
seed catalog and cached images may remain. If interrupted or cleanup
fails, inspect `docker compose -p drogular-hosting-server ps -a`, the
release directory and state files before retrying. Back up the state,
resolve the failure and move incomplete files aside only after checking
ownership and stopping that project. The installer refuses to overwrite
an incomplete release. For an intentionally stopped installed stack, use
`make multi-up LAYOUT=server`. Use the per-site commands for later image
updates. This stage does not switch between installed hosting versions.

**Live test.** Run `make test-bootstrap` with a Linux ARM64 or AMD64 Docker
engine. It fetches v0.6.0, checks the native image platform and verifies two invocations
of `server-up`. It compares status, container IDs, TLS and pins. It uses
a disposable root, a distinct project and random IPv4 loopback ports,
then tears them down. Its `BOOTSTRAP_TEST=1` mode skips host OS, systemd
and fixed-port checks only. The standard `make ci` runs offline bootstrap
tests so registry outages do not block unrelated changes. The separate
Server Bootstrap workflow tests v0.6.0 on both native Linux runners and
`make test-bootstrap VERSION=v0.5.0` on ARM64. It runs on pushes to main
that change the installer, its live test, release notes or the workflow itself.
It can also be started manually. Keep the test release compatible with
the checkout's Website lock.

### Systemd and unattended operation

On a Linux host with the system Docker daemon, finish the server installation
first. Keep this trusted tooling checkout at a stable absolute path, readable
by the server operator. Units use its Makefile even when the installed release
predates service management. The operator must own the server configuration
and state, have access to Docker and be able to run the server commands
without an interactive shell. Use a standard system installation of GNU Make
at `/usr/bin/make`. Stop any foreground collectors and backup watchers before
enabling their system services.

Run the preview and status as the operator. Run installation and removal
from the same trusted checkout with administrator privileges. By default
the service account comes from the owner of the state directory. Set
`SERVICE_USER` explicitly when previewing for another account.

```sh
make server-services-plan
sudo make server-services-install
make server-services-status
systemctl list-timers 'drogular-*'
journalctl -u drogular-monitor.service -n 30
```

The plan shows unit contents, changed filenames, schedules and the units
to enable. Installation verifies all seven files with `systemd-analyze`,
writes the managed files to `/etc/systemd/system`, reloads systemd and
enables the monitor and selected timers immediately. Each process runs
as the non-root operator with a private umask. Reinstall after moving
the checkout. Unchanged active services keep running. Check the JSON
status for `ActiveState`, `UnitFileState` and the most recent result.
A successful one-shot service normally shows as inactive between runs.

| Unit | Default schedule in server local time | Behavior |
| --- | --- | --- |
| `drogular-monitor.service` | At boot, every 60 seconds | Starts after Docker, restarts after 15 seconds on exit and uses the SQLite writer lock. |
| `drogular-backup.timer` | Daily at 02:00 | Runs one verified `backup-watch COUNT=1 KEEP=7` cycle. Manual backups are preserved. |
| `drogular-tls.timer` | Daily at 03:00 and 15:00 | Renews local certificates at seven days or on hostname changes and active ACME certificates at 30 days. |
| `drogular-update.timer` | Disabled by default, at minutes 05, 20, 35 and 50 when enabled | Checks selected running sites using existing update and rollback checks. |

Each timer runs its matching `.service`. Persistent timers can catch up
after downtime. Docker's `unless-stopped` policy owns container restarts.
The units never run `multi-up` at boot. An intentionally stopped site stays
stopped. An absent stack after `multi-down` requires `make multi-up LAYOUT=server`.
The monitor requests Docker on boot and records failed samples during outages.

TLS renewal takes the deployment lock, checks the active proxy's routes
and stages a replacement before changing the mounted files. It runs
`nginx -t`, reloads Nginx, checks the served certificate and probes HTTPS
for running bundled sites. Failure triggers an attempt to restore the
previous pair and reload it. A stopped proxy is left alone. Backup and
renewal report lock contention and can run again at the next timer tick.
To run either job immediately, use `sudo systemctl start drogular-backup.service`
or `sudo systemctl start drogular-tls.service`.

#### Opt in to automatic application updates

Configure noninteractive GitHub CLI discovery and GHCR pull access for the
service account first. See [per-site updates](#per-site-updates). Supply
the complete comma-separated list on each installation. The update service
runs one watcher iteration per selected site, skips previously rejected
digests and stops on the first error. A later timer tick retries.

```sh
make server-services-plan UPDATE_SITES=website,mini-store
sudo make server-services-install UPDATE_SITES=website,mini-store
```

Reinstall without `UPDATE_SITES` to disable future automatic updates. To
stop the monitor and timers and remove their managed files, run

```sh
sudo make server-services-uninstall
```

Removal leaves Docker, sites, TLS, backups and history in place. If a
one-shot job is running, retry once it finishes. Management refuses
symlinks, foreign files and edited unit contents. Review any conflicts
before retrying a failed operation. Changes across the unit set and
systemd manager are not atomic.

#### Preview and test without a system manager

On macOS use `make server-services-plan` or stage the files in a private
directory. A non-root `SERVER_ROOT` only stages production unit files.
They target `/` when deployed. Staging never calls systemctl and status
reports file presence only.

```sh
root=$(mktemp -d)
make server-init SERVER_ROOT="$root"
make server-services-install SERVER_ROOT="$root"
make server-services-status SERVER_ROOT="$root"
make server-services-uninstall SERVER_ROOT="$root"
make test-services
```

`make ci` includes the service tests. Linux hosts with systemd tools also
validate the generated units with the systemd parser. The Docker layout
test exercises renewal and live HTTPS with an expiring test certificate.

### Multiple sites on one Nginx instance

The optional multi-site stack requires Python 3.9+ (standard library only),
OpenSSL 3 and Compose with `!override` support. It ships with two applications built from the same
Website commit. It uses the production example and a separate Compose
project, `drogular-hosting-multi`. The single-site commands still work.

```sh
make build-multisite
make test-multisite
make multi-up
make multi-status
```

| Local URL | Docker service | Network |
| --- | --- | --- |
| [Website](https://website.localhost/) | `website:8080` | site-website |
| [Mini Store](https://store.localhost/demo) | `mini-store:8083` | site-mini-store |

Only Nginx joins both networks. It binds to 127.0.0.1 on ports 80 and 443.
Mini Store requires an exact HTTPS origin without a custom port. Keep
both ports free for `make multi-up`. Run `make multi-down` to remove this
stack. Demo sessions are in memory and disappear when the store stops.

The self-signed certificate covers both names. Browsers may show a trust
warning. To verify the sites without system DNS or trust changes, run

```sh
curl --noproxy '*' --cacert .multisite/tls/cert.pem --resolve website.localhost:443:127.0.0.1 https://website.localhost/
curl --noproxy '*' --cacert .multisite/tls/cert.pem --resolve store.localhost:443:127.0.0.1 https://store.localhost/demo
```

### Manage one site

Use the filename stem from `sites/` as `SITE`. These commands target the
multi-site project regardless of `ENV`. Run `make build-multisite` first
if the bundled images are missing.

| Command | Behavior |
| --- | --- |
| `make site-list` | List configured names and URLs without contacting Docker. |
| `make site-up SITE=website` | Start or update Website and wait for health. Start the shared proxy if needed. |
| `make site-down SITE=mini-store` | Stop Mini Store and retain its container for log inspection. |
| `make site-restart SITE=website` | Recreate Website with its current settings and wait for health. |
| `make site-status SITE=mini-store` | Show the selected container, including a stopped one. |
| `make site-logs SITE=website` | Print the last 100 log lines for Website. |

Starting one site on an empty stack creates the shared networks and
Nginx without starting other applications. A stopped site's URL can
return a gateway error. The proxy stays up even after the last site
stops. Use `make multi-down` to remove the entire stack.

Single-site commands require an exact catalog name and exclude Nginx.
A change to shared routes or networks requires `make multi-up`, which
starts **all** configured sites. This also applies when upgrading a
running proxy created before the routing label was introduced.
`make multi-config` alone does not apply changes to a running proxy.

### Site catalog

Each `sites/*.json` file defines one service. The filename without the
extension is its Compose name. Use lowercase DNS labels beginning with a
letter. Each site gets a dedicated network shared with Nginx.

For example, save this as `sites/preview.json` to run a second instance
of Website at `https://preview.localhost/`.

```json
{
  "host": "preview.localhost",
  "target": "website",
  "port": 8080
}
```

| Field | Meaning |
| --- | --- |
| `host` | Unique name under `.localhost` with a single label. |
| `target` or `image` | Choose one. Use `website` or `mini-store` for the bundled build targets, or provide a tagged image or digest. |
| `port` | Container HTTP port. The application must listen on this port. |
| `health_path` | Internal readiness path, default `/health/ready`. |
| `environment` | Public Mini Store numeric limits only. Mini Store derives its origin from `host`. |
| `secret_files` | Optional list of [file-backed credential references](#site-secrets). |
| `cpus` | CPU quota in core units. Defaults to 0.5. Use a number of at least 0.01 within the Docker host's capacity. |
| `memory_mb`, `pids`, `tmp_mb` | Limits for memory, process count and temporary storage. Defaults are 512 MiB, 64 and 32 MiB. |
| `internal` | Set to true to use an internal Docker network. Defaults to false. |

Custom images must support UID/GID 10001, a read-only root filesystem,
writable `/tmp` and curl for readiness checks. The build command builds
only the bundled targets. Supply other images separately.

- `make multi-config` validates the catalog and renders Compose and Nginx
  files under the ignored `.multisite/` directory.
- `make multi-validate` also checks Compose, updates the certificate when
  names change and runs `nginx -t`.
- `make multi-up` runs validation and applies the configuration. When
  removing or renaming sites, run `make multi-down` before editing the catalog
  so Compose can remove the previous networks.
- `make test-multisite` runs catalog tests and adds a temporary third site
  to a copy of the bundled pair. It checks redirects, TLS certificate changes,
  demo origins, assets, network isolation and independent outages. Temporary
  services use random loopback ports and are removed on exit.

The generated configuration and local key stay outside Git. Edit site
files in `sites/` and shared proxy settings in `nginx/conf.d/proxy.inc`.

### Preview public domains (0.7 development)

Run `make ingress-plan` to print the proposed routes as JSON. This offline
preview never changes Nginx, opens ports, checks DNS or requests certificates.
A site marked `public` is only a proposal. Current traffic stays on loopback.

For local use, create `ingress.json` in the repository root (ignored by Git).
For an initialized server, run `make ingress-plan LAYOUT=server` to read
`/etc/drogular-hosting/ingress.json` under the selected `SERVER_ROOT`.
The server never falls back to local mappings.

```json
{
  "domains": {
    "website": "drogular.org",
    "mini-store": "store.drogular.org"
  }
}
```

Keys are catalog file names without `.json`. Omit a site to keep it private.
A missing file or `{"domains": {}}` keeps every site private. Use one ASCII
hostname per site, without a scheme, port, wildcard or trailing dot. Names
are lowercased before checking uniqueness. Invalid input produces a nonzero
exit, diagnostics on stderr and no partial plan. Run `make test-ingress`
for isolated checks. See the [0.7 roadmap](docs/0.7.0.md).

### Check DNS and ingress readiness (0.7 development)

Install `dig` (dnsutils on Debian), use a local Docker engine and run
`make ingress-check` to inspect the configured names. Without a target
IP it prints diagnostics and fails readiness. On the intended host run

```sh
make ingress-check LAYOUT=server PUBLIC_IPV4="$VPS_IP"
# For NAT, specify the local interface separately.
make ingress-check LAYOUT=server PUBLIC_IPV4="$VPS_IP" BIND_IPV4="$LAN_IP"
```

Set the variables above to actual addresses. The bind address defaults to
the public IPv4. For the preview drill, map only Website to the unused
preview name. Set its A record to the public IP. Wait for old answers to
expire and compare independent resolvers before cutover. The check queries
one resolver via dig. It requires exactly the expected IPv4 address and no
AAAA records for each mapped name. Missing records, resolver errors and
mixed old/new A answers block readiness.

The command inspects Docker mappings and briefly binds TCP sockets without
listening. It recognizes the stack's own loopback mappings. If privileged
ports cannot be bound, it checks listeners with Linux `ss` (iproute2) or
macOS `netstat`. Unknown port ownership blocks readiness. Check permissions
and rerun on the target Linux host. The probe makes no persistent changes.

JSON `ready` covers local prerequisites only. Any failure exits nonzero.
External reachability stays unverified. During rollout allow inbound TCP
80 and 443 in the provider and host firewalls and, behind NAT, forward
both ports to the bind address. After activation verify the HTTP challenge
and HTTPS route from a separate network before moving live traffic.

### Rehearse public Nginx routing locally (0.7 development)

Use the local `ingress.json` above, the two application images from
`make build-multisite`, Docker Compose, curl and OpenSSL. The separate
`drogular-ingress-preview` project binds only IPv4 loopback. Keep ports
18080 and 18443 free. No DNS changes or trusted certificates are needed.

```sh
make ingress-challenge
curl --noproxy '*' --connect-to drogular.org:80:127.0.0.1:18080 \
  http://drogular.org/.well-known/acme-challenge/preview-token
make ingress-enable
make ingress-status
curl --noproxy '*' --connect-to drogular.org:443:127.0.0.1:18443 \
  --cacert .drogular-ingress-preview/current/tls/website/cert.pem \
  https://drogular.org/
curl --noproxy '*' --connect-to store.drogular.org:443:127.0.0.1:18443 \
  --cacert .drogular-ingress-preview/current/tls/mini-store/cert.pem \
  https://store.drogular.org/demo
make ingress-disable
```

The challenge rehearsal serves a sample token and rejects application
requests. HTTPS mode generates a two-day test certificate per mapped site
and sets the mapped Mini Store origin. Curl keeps the canonical Host and
SNI while connecting to the local ports. Do not install the test keys or
certificates on a server. The local virtual hosts use separate dynamic
loopback ports shown by `ingress-status`.

Edit the mapping and repeat `ingress-enable` to rehearse removal or addition.
This may recreate preview containers and interrupt demo sessions. Compose
and Nginx validate the candidate first. Failed startup or route checks
trigger an attempt to restart and recheck the previous configuration.
Use `ingress-disable` to remove the entire preview and its generated keys.
Use `LAYOUT=local` for this rehearsal. With `LAYOUT=server` these commands
control [actual server publication](docs/server-ingress.md). Run `make test-ingress-nginx` for the Docker regression suite
on dynamically allocated loopback ports.

### Rehearse ACME issuance and renewal (0.7 development)

Use a local checkout with the same prerequisites and domain mapping as the
Nginx rehearsal. Docker pulls pinned multi-platform images for Pebble, lego
and curl on first use. Stop any previous preview with `make ingress-disable`
before starting. This removes its disposable account and keys.

```sh
make tls-issue
make tls-status
make tls-renew
make tls-renew FORCE=1
make ingress-status
make ingress-disable
```

- `tls-issue` starts the challenge-only proxy and a disposable Pebble CA.
  An internal Docker network gives Nginx the mapped names as aliases.
  Lego writes HTTP-01 tokens into a shared webroot. Pebble validates them
  over port 9081. Only this rehearsal accepts that port in the Host header.
  No public DNS records or CA accounts are required. The ACME directory is
  fixed to Pebble. These certificates are for local testing only.
- `tls-status` verifies the leaf served for each hostname and prints the
  serial, UTC expiry and renewal flag. To use the curl examples above,
  replace each CA file with
  `.drogular-ingress-preview/current/tls/public/root.pem`.
- `tls-renew` requests replacements when 30 days or less remain.
  `FORCE=1` exercises renewal immediately. Issuance validates hostname,
  chain, remaining lifetime and key match before switching the certificate
  directory. Nginx checks and reloads the config. The client then verifies
  the served certificates and routes. A failed switch triggers rollback
  and verification. An unavailable CA leaves the deployed bundle in place.
- The private preview directory holds the lego account and client cache
  separately from read-only Nginx mounts. Never copy this state to a VPS.
  A stopped or recreated Pebble process loses its CA state. After a CA
  restart or mapping change, disable the rehearsal and issue afresh.
- `make tls-timer-plan` prints Linux systemd user unit files for a local
  rehearsal. The timer checks at 03:00 and 15:00 local time with up to 15
  minutes of jitter. It is not installed or enabled automatically. The
  existing server TLS timer handles local and active server ACME certificates.
- `make test-acme` uses temporary ports and an isolated project. It includes
  renewal, failure injection, stopping Pebble and checking continued HTTPS.
  A wrong-host verification diagnostic and failed CA lookup are expected
  in this test. Check the final test result.

### Site secrets

The bundled sites need no application credentials. Mini Store uses two
public numeric limits and a derived HTTPS origin. The application containers
use temporary storage under /tmp and have no persistent data volumes.
Nginx reads routing and TLS files. Keep the TLS private key, Docker registry
login, GitHub CLI credentials and CI tokens separate from the site catalog.
The Compose profiles and hosting.env select ports and images. Keep them free
of credentials too.

For an application that reads a token from a file, add the following field
to its site JSON. This example assumes a custom site called demo.

```json
{
  "secret_files": ["API_TOKEN_FILE"]
}
```

Names must be unique uppercase identifiers ending in `_FILE`, starting
with a letter. The application receives `API_TOKEN_FILE=/run/secrets/API_TOKEN_FILE`.
It must open that path itself. Only that site's container gets the read-only
Compose file mount. Another site using the same key has a different source.

```sh
make secret-set SITE=demo KEY=API_TOKEN_FILE
make secrets-check
make multi-up
```

Run these commands as the project owner. The first prompts without echo.
For automation, redirect a protected file into the command. Input from
stdin is preserved byte for byte, including any trailing newline. Accepted
sizes are 1–65536 bytes. Never put values in command arguments, Make
variables, shell history, JSON, or CI logs. On a server run `make server-init`
first, edit the server catalog and add `LAYOUT=server` to each command.
Use the same `SERVER_ROOT` when staging.

| Layout | Source for this example |
| --- | --- |
| Local | `.multisite/secrets/demo.API_TOKEN_FILE` |
| Server | `/etc/drogular-hosting/secrets/demo.API_TOKEN_FILE` |

Files are plaintext on the host. The owner-only directory (0700) protects
individual read-only files (0444) so the container user 10001 can read a
bind mount. Keep the directory private and never mount it wholesale.
Use encrypted host storage where required. Host administrators, Docker
operators and the selected application can read the value. Treat catalogs,
images and restore sources as trusted inputs. The checker verifies file
type, links, ownership, permissions and size. It cannot verify the credential
with its issuer. Missing or unsafe sources block rendering and bootstrap.

To rotate, repeat `secret-set`, then run `make site-restart SITE=demo`
to recreate the container. Atomic replacement leaves existing mounts on
the old file until recreation. Verify application access and revoke the old
credential with its issuer. To retire a reference, remove it from the
catalog, recreate the service, revoke access and remove the obsolete
source from protected storage. Configuration changes never delete sources.

Plans, monitoring and generated Compose configuration contain no secret
contents. Source names and paths are visible. `make site-logs` suppresses
output for sites with declared, generated or still-mounted secrets. Applications
must avoid logging credentials themselves. Docker retains application
logs independently, and raw Docker access bypasses this safeguard.

#### Migration and recovery

1. Review every catalog and custom image before upgrading. The only accepted
   inline environment values are decimal strings (1–10 digits) for
   `MINISTORE_DEMO_MAX_SESSIONS` and `MINISTORE_DEMO_SESSION_TTL_SECONDS`.
   Move other settings to application configuration. For credentials,
   implement file input in the application and replace inline values with
   references. Migrate all sites before provisioning since validation
   covers the entire catalog.
2. Provision fresh credentials, run `make secrets-check`, recreate affected
   services and revoke exposed credentials. Check old generated Compose
   files, container environments, Git history, CI artifacts and logs.
3. Treat old snapshots and before-restore directories as sensitive. Restrict
   access and review external copies and retention. Existing files are
   unchanged. A passing checksum only verifies integrity. Restore rejects
   unsupported inline environment values. For legacy data, recover the
   catalog in a private workspace, migrate it and create a fresh backup.
4. New manual and scheduled snapshots store references and public settings.
   Keep the actual credentials in a separate protected recovery system.
   Restore preserves existing secret files. On a new host, provision the
   referenced files after restoring the catalog and before starting sites.

### Resource and network isolation

| Site | CPU | Memory | PID limit | tmpfs | Internal network |
| --- | ---: | ---: | ---: | ---: | --- |
| Website | 0.5 | 768 MiB | 96 | 32 MiB | No |
| Mini Store | 0.5 | 512 MiB | 64 | 16 MiB | Yes |

To change a resource limit, edit the site's JSON file and run
`make site-restart SITE=website` with the appropriate name. CPU quotas
limit usage and do not reserve capacity. Size the limits for the Docker
host and the application's workload. Changes to `internal` affect the
network itself and require a stack-wide update.

Each application shares a bridge only with Nginx. The proxy health listener
on port 8080 binds to loopback inside its container. The HTTPS virtual
hosts are still reachable through the shared proxy. Network separation
does not replace application authentication.

`make test-multisite` applies a smaller quota to Preview, compares Docker
runtime settings with the site catalog, and checks all six directed
connections between three backends. It terminates the temporary Preview
process, checks that Docker restarts it and probes the other sites during
recovery. A deliberate `site-down` keeps a site stopped. A failed health
check alone does not trigger a restart.

### Local HTTPS

With the locked Website image available, run `make https-up` for a persistent
local site or `make test-https` for an isolated test. Both use OpenSSL 3,
curl and Docker Compose with support for `!override`. They use the production
example and resource limits without reading `.env.production`.

The test uses a separate Compose project and random loopback ports. It
removes its containers and network on success, failure or interruption.
It leaves the local certificate and any running `make https-up` stack intact.

| Command | Action |
| --- | --- |
| `make https-up` | Generate or reuse the certificate, validate Nginx and start the stack. |
| `make https-status` | Show the HTTPS containers and port bindings. |
| `make test-https` | Test both hostnames, redirects and diagnostic isolation in a temporary stack. |
| `make https-down` | Remove the HTTPS containers and network. Keep the local certificate. |

Open [localhost](https://localhost:8443/) in a browser. Expect a trust
warning because the certificate is self-signed. The test trusts only the
local certificate for these requests and maps `drogular` to loopback
without changing DNS, the hosts file or the system trust store.

```sh
curl --noproxy '*' --cacert .local-tls/server/cert.pem \
  --resolve drogular:8443:127.0.0.1 https://drogular:8443/
```

Nginx redirects HTTP on port 8093 to HTTPS on 8443 for `localhost` and
`drogular`, preserving the path and query string. Both ports bind only to
127.0.0.1. The internal health endpoint stays on the container network.
The certificate lasts 30 days. Running `make https-up` replaces it when
less than a day remains. Keep the ignored `.local-tls` directory private.
Never reuse this key or certificate on a public server.

### Website image versions

`make website-image` prints the tag used by the examples. It contains the
full Website commit ID, independent of the hosting release number. The
build exports that commit with Git, ignoring working tree edits, untracked
files and local file modes. It pins both Ubuntu stages by digest in a
temporary Dockerfile and sets `SOURCE_DATE_EPOCH` to the commit time.
The revision and base digest are recorded in OCI labels.

`make verify-website` builds twice on the current Docker builder, checks
that UID 10001 can read the favicon and compares image IDs before tagging.
The second build recompiles Website while sharing the toolchain and runtime cache. This checks local repeatability only. Package
repositories, upstream dependency tags and the native architecture can
affect a cold build. For deployment, record the registry digest separately.

### CI and Website updates

[Hosting CI and delivery](.github/workflows/hosting.yml) runs on pull
requests, pushes to main, version tags matching `v*` and manual dispatch.
The verification matrix runs natively on ARM64 (`ubuntu-24.04-arm`) and
AMD64 (`ubuntu-24.04`). Each runner checks the host and Docker engine,
checks out the locked public Website commit, builds both application
images and runs the regression suite. Each also exercises registry
round trips, a per-site update and rollback using a disposable registry.
Main pushes exercise systemd recovery on both platforms. A failure on
either runner blocks index assembly, publication and scheduled proposals.
Builds and tests use read-only repository permissions.

On pushes, each native job transfers a synthetic Restic repository and
its tested image bundle to a clean runner of the same architecture.
Recovery verifies the hosting commit in the export, container image IDs,
secret replacement, HTTPS and repeat startup before index assembly.

Run the core suite locally with `make ci`, then `make verify-multisite`,
`make test-registry` and `make test-updates`. To test a different Website
revision, fetch it in the Website checkout first. From the hosting root:

```sh
previous=$(python3 scripts/website_lock.py)
make pin-website REVISION="$(git -C ../drogular-website rev-parse origin/main)"
make ci
git diff -- website.lock compose.yaml .env.example .env.staging.example .env.production.example
```

`make check-lock` checks all five pins and runs update tests. To restore
the previous revision in the same shell, run
`make pin-website REVISION="$previous"`. Rebuild or reload the previous
images if necessary and run `make multi-up` to apply them. Review shell
and private env overrides before switching versions. Pin changes alone
do not modify running containers.

#### Optional scheduled updates

Set the repository Actions variable `WEBSITE_AUTO_UPDATE` to `true` to
enable the daily check at 05:27 UTC. Allow GitHub Actions to create pull
requests in the repository settings. The scheduler compares Website main
with the lock and skips the build if they match. A changed revision must
pass CI before a separate write-enabled job proposes the five pin changes
in a draft PR. The job starts from a fresh hosting checkout and never runs
the candidate's code. A previous PR for the same SHA suppresses duplicate
proposals, including after closure. There is no automatic merge or server
deployment. The draft links to its verification run.

#### Application image bundles

On main and version tag pushes the workflow retains two tested bundles
for 14 days, `hosting-linux-arm64-<commit>` and `hosting-linux-amd64-<commit>`.
Keep them separate. The application tags inside each archive are identical.
For local packaging after a successful `make ci`, run `make package-images`.
The output in `dist/images/` contains the two application images, platform
and image IDs, the Website lock and SHA-256 checksums. Nginx is separately
pinned in Compose. Use the matching hosting checkout and a compatible
Docker host. In the extracted artifact directory, verify before loading:

```sh
shasum -a 256 -c SHA256SUMS
cat images.txt
docker image load -i images.tar.gz
```

Loading restores the recorded image tags. Check for local tag conflicts
first. Keep the previous verified bundle for rollback.

### GitHub Container Registry

A push of a stable hosting tag such as `v0.4.0` runs the full CI pipeline
and then a separate publishing job. Branches, pull requests, prereleases,
manual runs and scheduled updates cannot trigger this job. Only the publisher
requests `packages: write`. It authenticates to GHCR using the job token.
Allow package creation for the repository owner and grant the hosting
repository write access if either package already exists.

After both native jobs succeed, a read-only job rehearses index assembly
against an isolated loopback registry. On an eligible stable tag a single
publisher downloads the same two bundles. It verifies checksums, lock,
platform, Website revision and image IDs before the first push. No image
is rebuilt by the publisher.

| Package | Compose variable |
| --- | --- |
| `ghcr.io/vsteshenko/drogular-hosting/website` | `WEBSITE_IMAGE` |
| `ghcr.io/vsteshenko/drogular-hosting/mini-store` | `MINISTORE_IMAGE` |

For each package the publisher stages `sha-<commit>-arm64` and
`sha-<commit>-amd64`, pulls each manifest by digest for its explicit
platform and compares the image ID to the tested bundle. Buildx assembles
a shared `sha-<commit>` index. Both indexes must list exactly the two
expected platform digests before either version alias is promoted.
The publisher verifies the version tags against those index digests.
No `latest` tag is created. Registry writes are separate operations and a
failed run can leave partial tags. Use only a completed release.

The GitHub Release contains the source archive, its SHA-256 checksum,
`registry.env` and `release.json`. The `registry-linux-multi-<commit>`
Actions artifact retains the same two metadata files for 90 days.
Reruns preserve existing GitHub Release assets.

- `registry.env` pins the multi-platform indexes for Compose. Docker
  selects a matching image for the host.
- `release.json` records `version`, `hosting`, `website` and a `platforms`
  object keyed by `linux/arm64` and `linux/amd64`. Each entry contains
  `website` and `mini-store` references pinned to the individual manifests.
  Bootstrap and the updater select this pair using the local CPU and
  require a matching Linux Docker engine. Server plans show the selected
  `release.platform` and `release.images`.
- Legacy single-platform metadata with `platform` and `images` is accepted
  only on the matching architecture. The original v0.5.0 release remains
  usable on ARM64. Older tooling cannot read the new schema. Upgrade the
  tooling before installing a multi-platform release. Saved deployment
  pins remain architecture-specific when moving backups between hosts.

### Per-site updates

Use the multi-site stack on Linux ARM64 or AMD64 containers. Authenticate
Docker for read access to the GHCR packages if necessary. Only running sites based on
the bundled `website` and `mini-store` targets are eligible. The updater does
not change the hosting checkout, site files, Nginx or other applications.

To use a trusted `release.json` extracted from the registry artifact:

```sh
make site-update-plan SITE=website RELEASE=/path/to/release.json
make site-update SITE=website RELEASE=/path/to/release.json
make site-status SITE=website
```

Omit `RELEASE` to discover the newest stable tag among the latest 100 tags
of `VSteshenko/drogular-hosting`. This requires GitHub CLI (`gh`) signed in
to github.com with repository and Actions read access. Discovery checks
successful push runs of `hosting.yml` at that tag's commit, downloads the
unexpired multi-platform artifact and matches its version and hosting SHA.
Discovery also recognizes legacy registry artifacts for the native platform.
When the newest tag lacks a verified artifact, no older release is selected.

```sh
make site-update-plan SITE=mini-store
make site-update SITE=mini-store
make site-watch SITE=website INTERVAL=900
```

The foreground watcher checks immediately, then every 900 seconds by
default (minimum 60). Stop with Ctrl+C. With `RELEASE` set it rereads that
file each cycle. No watcher starts during `multi-up` or CI. Use one watcher
per selected site. Concurrent deployments share a lock. A busy watcher
retries on the next poll.

The plan does not pull or restart containers. Applying a release validates
both pinned manifests, the native platform and the Website revision
labels before touching the running service. It pulls the pair and replaces
only the selected site, waits for Docker health and checks
the running image ID. Reapplying the same deployment skips recreation.
Older versions and changed metadata for an already recorded version are
rejected. Only trust files obtained from the release workflow.

Successful updates record the current pin and previous image reference
and ID under `.multisite/deployments/<site>.json`. A saved pin takes
precedence over the target's default image and shell overrides for that
site across restarts and configuration regeneration. Keep the previous
image and deployment state. Recreating a container can briefly interrupt
traffic and clears in-memory sessions.

#### Health checks and automatic rollback

Before replacement, the updater checks that the current image is still
available locally under the expected reference and ID. It verifies Docker
health and an HTTPS 200 through the running Nginx instance using the local
certificate. Website uses `/` and Mini Store uses `/demo`. A failed
preflight leaves the running container untouched.

After replacement, Compose waits up to 60 seconds for container health.
The updater checks the image ID and HTTPS route again, allowing up to
eight attempts for proxy DNS refresh. A failed startup or verification
triggers a local restore of the original image with no registry pull.
The restored container must pass the same checks. The command returns a
failure status even after successful recovery so automation can report
the rejected update.

The last accepted pin remains in `.multisite/deployments/<site>.json`.
The watcher skips the digest in `<site>.failed.json` until a different
image is available or a manual `site-update` succeeds. If the command
reports `ROLLBACK FAILED`, inspect `site-status` and `site-logs` and check
the previous local image before restarting. Avoid pruning images during
updates. This mechanism covers the update window only. It does not
restore application data or monitor failures after the update completes.

### Local registry and update tests

To test without GitHub credentials:

```sh
make registry-plan VERSION=v0.4.0
make registry-check
make build-multisite
make test-registry
make test-updates
```

The plan prints the staging tags, commit tags and version aliases.
The integration test packages native images, starts a temporary registry on Docker Engine loopback
using host networking, pushes and pulls both images, checks Compose
resolution and removes its registry and test tags. The test needs Docker
with Linux host networking. It does not contact GHCR.

`make update-check` runs offline metadata, discovery and polling tests.
`make test-updates` additionally starts three temporary sites, updates
Website from a distinct local image, verifies pin persistence and confirms
that Mini Store, Preview and Nginx retain their original containers.
The test rejects a mixed-revision image pair before replacing a container.
It then deploys a deliberately unhealthy Website image and checks the
restored image ID, digest, HTTPS response and deployment record.

To rehearse index assembly on a disposable Linux Docker host, extract
both bundles from one workflow run into `dist/bundles/arm64/` and
`dist/bundles/amd64/` in the matching checkout. Run
`sh tests/registry.sh multi` with Buildx installed. This loads both
archives, which can replace local application tags. The loopback registry
must be reachable from both the Docker daemon and the Buildx client.

### Multi-site monitoring and configuration backups

Run `make monitor` after `make multi-up`. It prints one JSON object keyed by
service name and exits nonzero if any service fails, including intentionally
stopped sites. Each entry reports Docker health and, for running containers,
restart count. Built-in sites also require HTTP 200 over verified local HTTPS
at `/` (Website) or `/demo` (Mini Store). A null `https` means the probe did
not run. Custom images and Nginx use Docker health only. The command does
not start or restart services.

#### Public HTTPS, DNS and certificate monitoring (0.7 development)

Use `make ingress-monitor` for one JSON report. It exits nonzero on a
critical condition. For continuous samples or the dashboard set
`INGRESS_MONITOR` explicitly. Existing monitoring defaults stay unchanged.

| Mode | Checks |
| --- | --- |
| `preview` | Read the active local preview, connect to loopback with the mapped SNI and Host, and verify HTTPS with the preview trust root. Skip public DNS. |
| `dns` | Query A and AAAA via dig. Without `PUBLIC_IPV4`, a populated IPv4 answer remains unverified. No HTTPS traffic. |
| `server` | Check active bindings with the public hostname, CA-specific trust and server ACME journal. The scheduled monitor selects this automatically when ingress is enabled. |
| `public` | Compare DNS to the required `PUBLIC_IPV4`, then connect directly to that IP on port 443 with the mapped hostname and system trust store. |

The standalone report defaults to preview locally and server on a server.
The public probe keeps using the expected address during DNS drift. An
HTTP 200 in that case describes the intended endpoint. It does not show
where another resolver sends visitors. Run from a separate network to
check the outside path. The probe expects HTTP 200 on `/demo` for Mini
Store and `/` for other sites. It does not follow redirects.

```sh
# With an active local HTTPS rehearsal
make ingress-monitor
make monitor-dashboard INGRESS_MONITOR=preview COUNT=1
make monitor-watch INGRESS_MONITOR=preview COUNT=1
make monitor-history LIMIT=1
make tls-history LIMIT=10

# DNS alone, before cutover
make ingress-monitor INGRESS_MONITOR=dns

# With the intended address and publicly trusted TLS
make ingress-monitor INGRESS_MONITOR=public PUBLIC_IPV4="$VPS_IP"
make server-health INGRESS_MONITOR=public PUBLIC_IPV4="$VPS_IP"
```

Preview mode uses preview containers for the dashboard and samples.
`monitor-watch` stores the optional `ingress` section in the existing SQLite
history, with the same retention settings. It includes the serial and expiry
of the certificate actually served. At 30 days or less the dashboard warns.
At 7 days or less the status becomes critical. A DNS error, unexpected
address, AAAA record, failed TLS verification or failed HTTP check is critical.

`tls-history` reads the last local ACME issue and renewal attempts, newest
first. The journal keeps up to 1,000 entries under
`.drogular-ingress-preview/acme.sqlite3` after shutdown. It stores times,
actions, domain names, session identifiers and outcomes. Skipped renewals
do not count as attempts. The active preview shows the latest outcome per
domain for that session. A failed attempt warns even if HTTPS still works.
Use `LAYOUT=server` for the separate server journal under the private ACME directory.

#### Continuous monitoring

Run the collector in the foreground. Stop it with Ctrl+C. Use a second
terminal to read the last 20 samples, newest first.

```sh
make monitor-watch
make monitor-history LIMIT=20
```

For a bounded run, use `make monitor-watch INTERVAL=10 COUNT=3`. The first
sample starts immediately. The collector waits `INTERVAL` seconds after
each completed sample (default 60, range 1–86400). `COUNT=0` runs until
stopped. A positive count up to 1000000 ends after that many samples.

Each output line is a JSON object with a UTC start timestamp, collection
duration in milliseconds, overall health and per-service results. The
collector reloads the catalog on each pass. It records failed checks and
continues polling. A completed bounded run exits successfully even if a
sample was unhealthy. Use `make monitor` for a one-time pass/fail check.

For running containers, Docker stats supply CPU percentage (which can
exceed 100 on multiple cores), memory usage as a percentage of the limit
and the number of tasks (PIDs). Missing stats appear as `resources: null`
and do not affect health. Restart counts reset on container replacement.

History persists in `.multisite/monitor/history.sqlite3` across collector
restarts. Only one collector can write per multi-site directory. Each
successful write retains the newest `KEEP` samples (default 1440).
Lowering `KEEP` discards older samples on the next write. Both `KEEP` and
`LIMIT` accept 1–100000. The history command returns a JSON array and
works without Docker. An empty history returns `[]`. Configuration
snapshots exclude monitoring history.

#### Live terminal dashboard

Run `make monitor-dashboard` from the checkout on macOS or Linux. No
server setup or SQLite writer is required. The dashboard reads live data
without starting containers or writing history. Host metrics work before
the first deployment. Services show `not-configured` until Compose is
generated and `not-running` when stopped. Run `make multi-up` for live
container statistics and site HTTPS checks.

```sh
make monitor-dashboard
make monitor-dashboard INTERVAL=2
make monitor-dashboard COUNT=1
make monitor-dashboard LAYOUT=server
```

The terminal refreshes five seconds after each completed sample by default.
Press Ctrl+C to exit. Green means healthy, yellow indicates a warning and
red indicates a critical condition. Missing measurements appear as `--`.
Set `NO_COLOR=1` to disable colors. With `TERM=dumb` frames print in sequence.
Redirected output defaults to one plain snapshot. Use a positive `COUNT`
for a fixed number of frames. For staged servers also pass `SERVER_ROOT`.

On macOS, Mach counters measure aggregate CPU use and uptime including
sleep. RAM usage is an estimate based on physical memory minus free,
inactive and speculative pages from `vm_stat`. It can differ from Activity
Monitor. Project disk space belongs to the Mac. Docker storage totals
come from Docker Desktop when available. The Linux VM filesystem and
systemd checks are skipped on macOS.

To save host metrics locally, run the following commands. Local thresholds
use the same [settings](#monitoring-thresholds) in `.multisite/monitoring.json`
(or `$MULTI_DIR/monitoring.json`).

```sh
make monitor-watch HOST_METRICS=1 COUNT=3 INTERVAL=5
make monitor-history LIMIT=3
```

#### Linux server resources and health

Run these commands from the tooling checkout after initializing the server.
They select the server layout automatically. Pass the same `SERVER_ROOT`
for a staging installation.

```sh
make server-monitor
make server-monitor-history LIMIT=20
make server-health
```

- `server-monitor` prints a fresh JSON sample with `host`, per-service
  `services`, UTC `timestamp`, collection duration, `status`, `critical`
  and `healthy`. It returns success when it can produce a report, including
  an unhealthy one.
- `server-health` runs the same live probes and prints a smaller summary
  with `status`, `healthy`, `critical` and `warnings`. Use it in scripts.
  A critical condition returns a nonzero exit code. Warnings alone return
  success. Neither live command writes a sample or changes services.
- `server-monitor-history` reads the most recent server samples from
  SQLite, newest first, without Docker or systemd. It includes the host
  metrics and overall status. Older samples without host metrics do not
  count toward `LIMIT`. Use `make monitor-history LAYOUT=server` for full
  entries including older site-only records.

The existing `drogular-monitor.service` runs `monitor-watch LAYOUT=server`.
Each cycle adds host data to the same JSON record in
`/var/lib/drogular-hosting/monitoring/history.sqlite3`. The interval, single
writer lock and retention rules above still apply. No schema migration or
second service is required. Restart an already running collector once after
updating the checkout with `sudo systemctl restart drogular-monitor.service`.
For a standalone test with the service stopped, use
`make monitor-watch LAYOUT=server COUNT=1`. The local collector continues
to record only the application stack by default.

| Host field | Meaning |
| --- | --- |
| `cpu_percent` | Aggregate busy CPU over a 250 ms sample of Linux `/proc/stat`, from 0 to 100. I/O wait counts as idle. |
| `memory` | Total and available bytes from `/proc/meminfo`, with used percent based on MemAvailable. |
| `uptime_seconds` | Whole seconds since boot from `/proc/uptime`. |
| `disks` | Capacity, available bytes and free percent for root, server state, backups and Docker's data directory. Paths can share one filesystem. |
| `docker` | Counts and estimated bytes for images, containers, local volumes and build cache from `docker system df`. Categories can share storage. |
| `backups` | Regular file sizes under backups, count of snapshot candidates, invalid count and UTC creation time and age of the newest checksum-verified manual or automatic snapshot. Symlinks and future timestamps cannot establish freshness. |
| `systemd` | Load, active and enablement states and last result for the seven managed units. Staging skips the host manager. |

Unavailable probes return null and add warnings so the remaining metrics
are still recorded. Snapshot checks
cache timestamps for up to 256 unchanged files in the collector process.
Snapshot contents and service environment variables are excluded from host
metrics. Backup age measures local configuration snapshots only.

#### Monitoring thresholds

Optionally create `/etc/drogular-hosting/monitoring.json` (under
`SERVER_ROOT` when staging). The defaults below apply to omitted keys.
The collector reads the file each cycle. Invalid settings or a symbolic
link produce `thresholds.unavailable` and restore all defaults for that
sample. Inspect `host.thresholds` for the effective values.

```json
{
  "cpu_warn_percent": 90,
  "memory_warn_percent": 90,
  "disk_warn_free_percent": 15,
  "disk_critical_free_percent": 5,
  "backup_warn_hours": 36
}
```

Use whole percentages from 1 to 100 and a backup age from 1 to 8760
hours. The critical free-space threshold must be lower than the warning
threshold. Thresholds include equality. CPU, memory and backup age alert
at or above their limits. Disk space alerts at or below its limits.

- `ok` means all probes passed without warnings.
- `warning` covers high usage, low free space, missing, invalid or stale
  backups, unavailable probes and inactive or missing expected units.
  An intentionally disabled update timer and idle one-shot jobs are normal.
- `critical` covers a failed systemd job, critically low free space, invalid
  site catalog or an unhealthy Docker or HTTPS service. Intentionally stopped
  sites also fail the application check. The collector keeps recording
  critical samples and never restarts a site or deletes data in response.

#### Configuration snapshots

Create a local snapshot without starting Docker and check its integrity.

```sh
snapshot=$(make -s backup) && make backup-verify BACKUP="$snapshot"
```

Each run writes a new private JSON file under `backups/` with a UTC timestamp,
the validated site catalog, `website.lock` and existing deployment and failure
records for configured sites. Format 2 also records the validated domain
mapping from `ingress.json` in the checkout or the selected server configuration
directory. An absent file is stored as null. Invalid mappings abort capture.
Avoid editing the catalog or domain assignments during capture.
A concurrent deployment blocks the snapshot. Retry after the update ends.

Treat snapshots as sensitive. Public limits and reference names remain
visible. See [migration and recovery](#migration-and-recovery) for legacy
inline credentials. Copy snapshots to protected storage outside this host. The embedded SHA-256
checksum detects accidental changes and provides no proof of origin.
Snapshots exclude ACME accounts, TLS files, public IP and activation state,
separate environment files, Docker images,
application data and volumes. Keep the matching hosting checkout separately.

#### Scheduled snapshots and rotation

Run `make backup-watch` in the foreground to capture a snapshot immediately
and wait 86400 seconds after each attempt. Stop with Ctrl+C. The command
needs no Docker daemon and does not install a system service. Only one
scheduler may run in the same backup directory.

```sh
# Keep the latest 14 verified automatic snapshots, waiting six hours between runs.
make backup-watch INTERVAL=21600 KEEP=14
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `INTERVAL` | 86400 | Seconds between attempts, from 1 to 604800 |
| `KEEP` | 7 | Number of verified automatic snapshots to retain, from 1 to 10000 |
| `COUNT` | 0 | Run indefinitely or stop after 1 to 1000000 attempts |

Automatic snapshots use the same verification command as manual ones.
Each successful cycle prints a JSON line with the new file path and the
number of files removed. Rotation runs only after the new file passes
verification. It applies only to recognized automatic snapshots under
`backups/automatic/`. Lowering `KEEP` can delete older copies on the next
successful run. Manual snapshots, symbolic links and damaged snapshots
are excluded. Check disk space and review warnings for skipped files.

If a deployment holds the lock or a capture fails, the scheduler reports
the failure on stderr and retries at the next interval. A bounded run
exits nonzero if any attempt failed, even after a later success.

#### Encrypted off-host backups and disaster recovery

Use a separately mounted network disk and Restic to retain the latest
14 verified copies. Follow the [setup and recovery runbook](docs/disaster-recovery.md)
to create private settings, escrow the key and prepare consistent data
exports. With offsite.json configured, the existing backup timer also
publishes the local snapshot. The local retention limit stays independent.

```sh
make offsite-backup LAYOUT=server
make offsite-list LAYOUT=server
make offsite-check LAYOUT=server
```

`dr-fetch` stages a verified snapshot for the existing restore-plan workflow.
`dr-data` recovers an optional export into an absent destination. `dr-verify`
checks recovery and reports snapshot age and elapsed recovery time.
Run `make test-offsite` and `make test-dr` with synthetic fixtures.

#### Restore a configuration snapshot

Use a trusted manual or automatic snapshot outside the destination directories.
Use a checkout with the same `website.lock` and matching Compose defaults.
Stop update watchers and pause other configuration edits during recovery.
Stop any active local preview with `make ingress-disable` before applying changes.
Run `make ingress-disable LAYOUT=server` before applying server changes.
For a running stack, use `make multi-down` before applying a plan that
removes or renames services.

```sh
make restore-plan BACKUP=/path/to/snapshot.json
```

Review the JSON plan. It lists files to add, replace or remove in `sites/`
and `.multisite/deployments/`. The logical path `config/ingress.json` refers
to the checkout's `ingress.json` locally or the server configuration directory.
**Managed JSON files missing from the snapshot will be removed**, including
newer sites and release pins. A format 1 snapshot from 0.6.0 has no domain
mapping and proposes removal of an existing ingress file. Save any needed
assignments before proceeding. Format 2 requires the updated restore tooling.
The plan lists domain assignments and marks activation false. Follow the
[DNS and TLS recovery checklist](docs/disaster-recovery.md#recover-public-domains)
before cutover.
The plan omits environment values. Check the trusted source separately
for image and environment changes. Copy the full `confirm` value to apply.

```sh
make restore BACKUP=/path/to/snapshot.json CONFIRM='paste-the-plan-token-here'
```

The token binds the proposed configuration to the current files and paths.
Regenerate the plan if they change. Restore checks the checksum, catalog,
deployment records and Website pins. Restore accepts the standard directories of the selected
layout. Custom local path overrides remain unsupported. The command takes the deployment lock and saves the original
JSON files and change list under `backups/before-restore-*/`. Protect
these directories like snapshots. They are excluded from automatic rotation.

Writes replace individual files atomically. If a write or verification fails,
restore attempts to roll back the file contents. A crash or power loss
can interrupt the sequence. In that case inspect `changes.json`, recover
originals from the saved directory and remove newly added files as needed.
Restored files have private permissions.

Restore leaves Docker, generated configuration, TLS keys and monitoring
history untouched. Run `make multi-validate` to regenerate and check the
configuration. When ready, run `make multi-up` and `make monitor` to
apply and check the restored sites.

### Release verification

Run the following commands at the repository root with the locked
Website checkout available.

```sh
make verify-multisite
make test-release
```

The first command compares local build IDs for Website and Mini Store
after recompiling each target. The second runs `test-integration` (including
smoke tests for all three profiles), `test-https` and `test-multisite`.
The suites use temporary Docker projects and random loopback ports.
They leave locally built images and the single-site development certificate
available for reuse.

### Make commands

Run `make` to see the available commands and selected environment file.
Commands target the local stack by default. Add `ENV=staging` to select
the staging stack. Use `ENV=production` for the production stack.

| Command | Action |
| --- | --- |
| `make server-layout` | Preview persistent server paths as JSON. |
| `make server-init` | Initialize missing server paths and seed a new catalog. |
| `make server-check` | Check Linux ARM64 or AMD64 server readiness and print JSON. |
| `make secret-set SITE=demo KEY=API_TOKEN_FILE` | Set or rotate a site secret. |
| `make secrets-check` | Check declared secret sources without displaying values. |
| `make monitor-dashboard` | Watch local or server health and resources in the terminal. |
| `make server-monitor` | Read live server and application metrics. |
| `make server-monitor-history` | Read server resource history from SQLite. |
| `make server-health` | Return a live health summary and fail on critical conditions. |
| `make server-services-plan` | Preview managed systemd units and schedules. |
| `make server-services-install` | Install the monitor and maintenance timers. |
| `make server-services-status` | Report managed unit states as JSON. |
| `make server-services-uninstall` | Stop and remove managed units. |
| `make test-services` | Test unit management and scheduled jobs. |
| `make server-plan VERSION=v0.6.0` | Preview a verified release installation. |
| `make server-up VERSION=v0.6.0` | Bootstrap the server or verify the same installation. |
| `make server-status` | Report the active hosting release and service health. |
| `make test-server` | Run isolated readiness, layout and bootstrap tests. |
| `make test-bootstrap` | Exercise the published v0.6.0 release with Docker. |
| `make up` | Start the stack and wait up to 45 seconds for health. |
| `make down` | Remove the selected stack and its network. |
| `make restart` | Validate the configuration, then recreate containers to apply changes. |
| `make status` | List running and stopped containers. |
| `make logs` | Print the last 100 log lines per service. |
| `make validate` | Check Compose syntax and run `nginx -t` in a temporary container. |
| `make test` | Run smoke tests in all three example environments. |
| `make test-integration` | Run smoke, HTTP and recovery tests in all three environments. |

Validation requires Docker Engine and may create the project network.
Use `make restart` after editing mounted Nginx files.

### Configuration

To override the defaults, copy `.env.example` to `.env` and edit the file.

- `HTTP_PORT` sets the host port (default `8090`). If you change it,
  update the port in the curl command above.
- `WEBSITE_IMAGE` selects the application image. Use an immutable registry
  digest in `.env.production` before deploying to a server.
- `NGINX_IMAGE` selects the image. All examples pin the same Nginx
  digest. The image must include the `nginx` user and `wget`.

Make selects the project explicitly, even when `COMPOSE_PROJECT_NAME`
is exported. The project names are `drogular-hosting`,
`drogular-hosting-staging` and `drogular-hosting-production`.
If you previously used a custom project name, stop that stack with its
original settings before switching to these commands.

### Local staging environment

Make uses `.env.staging.example` unless `.env.staging` exists. Copy the
example to `.env.staging` to customize the second instance. The default staging
port is 8091 on IPv4 loopback. Both
instances share the same Nginx configuration on disk. Shell variables
override values from either env file.

```sh
make validate ENV=staging
make up ENV=staging
curl -i http://127.0.0.1:8091/healthz
make down ENV=staging
```

Keep local overrides in the ignored files `.env` and `.env.staging`. Commit only example values.

### Production

Use Make to load both Compose files and select the dedicated
`drogular-hosting-production` project. The default `.env.production.example`
pins the tested Nginx image by digest. Copy it to `.env.production` for
local overrides. Check exported `HTTP_PORT` and `NGINX_IMAGE` values
before starting because the shell takes precedence.

```sh
make validate ENV=production
make up ENV=production
make status ENV=production
curl -i http://127.0.0.1:8092/healthz
make down ENV=production
```

The production stack binds to loopback only. Public ingress and TLS remain disabled. All three stacks mount the same
Nginx files. Use a separate checkout on a production host.

Nginx has 0.5 CPU, 128 MiB and 64 PIDs. Website has 0.5 CPU, 768 MiB and 96 PIDs. Review
them under representative load before serving traffic. Docker restarts
each container on exit unless manually stopped. An unhealthy status alone
does not trigger a restart.

### Nginx configuration

All environments set request and connection timeouts and send
`X-Content-Type-Options` and `Referrer-Policy` even on error responses.

Rebuild older Website images with `make build-website` and run
`make restart` if the icon returns 404. The Website runtime user (UID 10001)
must be able to read `public/favicon.ico`. The smoke test compares the
proxied ICO response with the file in the container.

Keep process settings and shared HTTP directives in `nginx/nginx.conf`.
Nginx loads server blocks from `nginx/conf.d/*.conf`. The directory mount
replaces the image's bundled configuration. Keep `default.conf` as the
only default server on container port 8080 so the health check continues
to work.

### Smoke tests

Run `make test` with the example Website image available. The script starts
temporary Compose projects in sequence using ephemeral loopback ports, checks
the home page, favicon, diagnostic route isolation,
Nginx syntax, loopback bindings and HTTP responses, verifies runtime permissions for both services,
checks production limits and restart policies, then removes each test stack.

### Integration tests

Run `make test-integration` after building the locked Website image. Both
test commands ignore `ENV` and use temporary Docker projects on random
loopback ports. You can leave the regular local stack running.

The extended suite sends requests through Nginx and checks the following.

- English and German pages render localized content.
- Versioned documentation, code samples and search results return the expected HTML.
- CSS, JavaScript and PNG responses match the MIME types and files in the
  Website container. The smoke suite also checks the ICO file.
- Missing pages, unsupported documentation versions and internal routes
  return 404. Responses include the configured security headers.
- While Website is stopped, Nginx still serves `/healthz` and returns a
  gateway error for the home page. The suite recreates Website, waits for
  traffic to recover through the existing proxy, then restarts Nginx and
  checks the German home page again.

These are HTTP tests. They do not execute JavaScript or check visual layout.
Update the expected routes and content in `tests/integration.sh` when the
pinned Website revision changes its public pages.
