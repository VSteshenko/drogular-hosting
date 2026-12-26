# Operating 0.6.0 over SSH

Use a trusted Linux ARM64 or AMD64 host with systemd, Docker Engine and
Compose v2, GNU Make, Python 3.9+, curl and OpenSSL. Use an operator with
local Docker socket access. Check registry access and free loopback ports
80 and 443. See the [host checks](../README.md#linux-server-readiness).
Run commands from the trusted hosting checkout matching the release.

## First installation

Connect with `ssh operator@host`. Have the administrator provision
`/opt/drogular-hosting` (code), `/etc/drogular-hosting` (configuration and
secrets) and `/var/lib/drogular-hosting` (state, TLS, history and backups)
for the operator with mode 0700. Once the release is available, run

```sh
export LAYOUT=server
make server-check
make server-plan VERSION=v0.6.0
make server-up VERSION=v0.6.0
make server-status
make monitor
make server-services-plan
sudo make server-services-install
make server-services-status
```

Set `LAYOUT=server` again in each SSH session. Repeat the same
`server-up` and compare the version, commit and container IDs. Check both
routes on the server with `make monitor`. To inspect Website from your
workstation, keep this tunnel open in a separate terminal.

```sh
ssh -N -L 127.0.0.1:8443:127.0.0.1:443 operator@host
```

Copy only the public certificate over the trusted connection.

```sh
scp operator@host:/var/lib/drogular-hosting/tls/cert.pem ./hosting-cert.pem
curl --fail --cacert ./hosting-cert.pem --connect-to website.localhost:443:127.0.0.1:8443 https://website.localhost/
```

## Moving from 0.5.0

1. Freeze changes. Use the old checkout to run `make backup` and
   `make backup-verify BACKUP=/absolute/path/to/snapshot`. Protect older
   snapshots as sensitive. Preserve the old catalog, lock, image pins and
   TLS separately. Export application data consistently.
2. Stage a separate host. Run `make server-init LAYOUT=server` and review
   each site in the server catalog. Keep only `MINISTORE_DEMO_MAX_SESSIONS`
   and `MINISTORE_DEMO_SESSION_TTL_SECONDS` as inline Mini Store settings.
   Adapt applications to read declared secret files. Rotate exposed values
   and use [secret provisioning](../README.md#site-secrets). Keep the
   original snapshot intact. Choose native release pins on the new host.
3. Follow the installation steps above. Bootstrap refuses to switch an
   installed hosting version in place. Restore application exports using
   their application tools. Verify HTTPS and data before switching traffic.
   Keep the old host available for rollback and avoid concurrent writes.

## Reboot, rollback and removal

Record the commit, image IDs, boot ID from `/proc/sys/kernel/random/boot_id`,
timer schedule and latest backup. During an approved maintenance window,
reboot the test VM, reconnect and verify a changed boot ID. Check
`systemctl is-active docker drogular-monitor.service`,
`systemctl list-timers 'drogular-*'`, `make server-services-status`,
`make server-status`, `make monitor` and `make server-health`. Verify the
next scheduled snapshot with `make backup-verify BACKUP=...`. Docker
restarts previously running sites. Intentionally stopped sites stay down.

On failure, inspect `journalctl -b -u drogular-monitor.service`, disk
space and `make site-status SITE=website`. Check mounts and permissions
before retrying a backup. Preserve cached images. A rejected site update
returns an error even after automatic rollback. Compare the previous ID
and HTTPS result before retrying. For a failed migration, stop writes,
reconcile any new data and switch back to the preserved host.

Before removing services, verify an independent copy using the
[recovery guide](disaster-recovery.md). Run `sudo make server-services-uninstall`
then `make multi-down LAYOUT=server`. Keep all three directories, volumes,
backup credentials and image caches until recovery has been tested.
