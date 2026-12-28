# Changelog

## 0.7.0 (unreleased)

- Map public domains to individual sites, check DNS and bind addresses,
  and enable Nginx HTTP-01 and HTTPS explicitly on a server.
- Issue and renew per-site certificates with isolated ACME accounts.
  Verify live routes after rotation and revert on failure.
- Monitor DNS, TLS expiry and certificate operations alongside site health.
  Detect changes to generated Nginx files before deployment or renewal.
- Restore domain mappings privately. Recreate secrets and reissue
  certificates before publishing on a replacement host.
- See the [candidate notes](releases/v0.7.0.md) for deployment prerequisites
  and outstanding external checks.

## 0.6.0

- Build and test Website and Mini Store natively on Linux ARM64 and AMD64.
  Publish shared GHCR indexes and select platform-specific release pins
  during installation and updates. Preserve ARM64-only release support.
- Add optional [encrypted network backups and disaster recovery](docs/disaster-recovery.md)
  with Restic, verified readback, 14-copy retention, staged configuration
  and data recovery, and clean-runner recovery tests on both architectures.
- Add per-site Compose secret files, hidden input, atomic rotation and
  validation with `make secret-set` and `make secrets-check`. Suppress
  site logs for declared secret mounts and keep contents out of snapshots.
- **Migration required for custom environments.** Only public numeric
  Mini Store limits remain valid inline. Review the
  [migration instructions](README.md#migration-and-recovery) before upgrading.
- Watch host and container health with `make monitor-dashboard` on macOS
  and Linux. Add native macOS CPU, RAM and uptime metrics and opt into
  local SQLite recording with `make monitor-watch HOST_METRICS=1`.
- Collect Linux host, disk, Docker, backup and systemd metrics alongside
  site checks in the existing SQLite history. Inspect live samples with
  `make server-monitor` and recent results with `make server-monitor-history`.
- Report warnings and critical conditions with `make server-health`.
  Reload optional thresholds from the server configuration each cycle.
- Preview, install, inspect and remove systemd units with the
  `server-services-*` commands. Start monitoring on boot, schedule
  verified backups and opt in to updates with `UPDATE_SITES`.
- Renew local TLS certificates on a timer. Verify the served certificate
  and running sites after reloading Nginx. Attempt rollback on failure.
- Preview and install a pinned GitHub release with `make server-plan` and
  `make server-up`. Activate the release after Docker and HTTPS checks.
  Inspect the installed version and running services with `make server-status`.
- Test first installation and repeatability with the published v0.5.0
  release using `make test-bootstrap` on temporary loopback ports.
- Create a private server environment file independently of the caller's
  default file permissions.
- Preview and initialize persistent server directories with
  `make server-layout` and `make server-init`. Select `LAYOUT=server`
  for multi-site commands, backups and recovery. Local paths remain
  the default.
- Test server initialization, restore isolation and persistence of TLS
  certificates and monitoring history across stack recreation.
- Inspect Linux ARM64 and AMD64 host readiness with `make server-check`. Report
  Docker and Compose compatibility, system tools, capacity and loopback
  port conflicts as JSON. Recognize an existing multi-site proxy.
- Run isolated readiness tests with `make test-server` and repeat the
  live check on both native Linux runners.

## 0.5.0

This release adds monitoring and configuration recovery for local multi-site
deployments. Snapshots cover the site catalog, Website revision lock and
deployment records. Application data, Docker volumes and TLS keys remain
outside the scope of these backups.

### Added

- Check container health, restart counts and HTTPS responses across all
  sites with `make monitor`.
- Track CPU, memory and PID usage with `make monitor-watch`. Review recent
  samples from the local SQLite database with `make monitor-history`.
- Save a configuration snapshot with `make backup` and check its integrity
  with `make backup-verify`.
- Schedule verified snapshots with `make backup-watch`. Rotate automatic
  copies separately so manual backups are preserved.
- Preview files to add, replace or remove with `make restore-plan`. Apply
  the reviewed plan with `make restore` and its confirmation token.
- Save the original files before restoring and attempt to roll back changes
  if a write or verification fails.

## 0.4.0

- Attach the source archive, checksum and verified ARM64 image references
  to each new stable GitHub Release after publication succeeds.
- Verify Docker health and HTTPS before and after each site update. Restore
  the previous local image on failure and skip rejected digests in the watcher.
- Plan and apply per-site digest updates from a registry artifact. Add
  optional foreground polling, persistent pins and previous-image records.
- Publish tested ARM64 Website and Mini Store images to GHCR on stable
  version tag pushes. Export verified digest references and release metadata.
- Add registry planning, bundle validation and local round-trip tests.
- Run ARM64 builds and regression tests in GitHub Actions and locally.
- Package tested application images and checksums for version tag pushes.
- Validate and update Website pins together. Optionally propose tested
  upstream revisions in draft pull requests.

## 0.3.0

This release adds local multi-site hosting. Existing single-site commands
remain available. Public DNS, trusted TLS and deployment to a remote
server are outside the scope of this release.

### Added

- Verify both application builds with `make verify-multisite` and run the
  full regression suite with `make test-release`.
- Configure CPU limits per site. Verify runtime quotas, network membership,
  direct backend isolation and automatic recovery after an application exit.
- Bind the multi-site Nginx health listener to container loopback.
- List, start, stop, recreate and inspect individual sites. Check the
  running proxy's routing label before applying per-site changes.
- Generate Compose services, isolated networks, Nginx routes and certificate
  names from a validated JSON file per site. Test adding a third site.
- Route Website and Mini Store through one local HTTPS proxy with separate
  backend networks and a shared local certificate.
- Build both applications from the locked Website revision.
- Test virtual hosts, demo session origins and independent service outages.

### Fixed

- Make generated routes readable by the Nginx container under a restrictive
  host umask while keeping the parent directory private.

## 0.2.0

This release supports local deployment and HTTPS testing. Public DNS,
trusted certificates and server deployment remain outside this release.

### Added

- Verify permissions, production limits and restart policies for both services.
- Add a loopback-only HTTPS stack for `drogular` and `localhost` with
  certificate verification and HTTP redirect tests.
- Add `make test-integration` for localized pages, documentation, static
  resources, error responses and recovery after service interruptions.
- Build the locked Website commit against a pinned Ubuntu image and tag it
  with the full Git revision. Check local build IDs and running containers.
- Serve Drogular Website through Nginx in all three environments.
- Wait for application readiness and keep internal diagnostics private.
- Add a local Website image build command and combined service logs.
- Run end-to-end smoke tests on ephemeral ports alongside running stacks.
- Serve the original Website favicon and verify its MIME type and bytes.

## 0.1.0

### Added

- Docker Compose stacks for local, staging and production on IPv4 loopback
  ports 8090, 8091 and 8092 respectively.
- Modular Nginx configuration with a health endpoint, a default 404 response,
  request timeouts and response headers.
- A digest-pinned image, an unprivileged user, a read-only root filesystem
  and rotated container logs.
- Production CPU, memory and PID limits with an `unless-stopped` restart policy.
- Make commands for validation, lifecycle management, diagnostics and smoke tests.

### Scope

This release provides the hosting infrastructure only. It does not expose
a public endpoint, terminate TLS or deploy Drogular Website.
