# Network backups and disaster recovery

The operator policy is **the newest 14 verified snapshots** on a separately
mounted network disk. Manual and scheduled off-host captures share that
limit. Local automatic snapshots still use `KEEP` (seven by default).
Fourteen successful daily captures normally span about two weeks. Failed
runs, manual captures and stale data exports change the actual coverage.

## Prepare the destination

Install Restic on the source and recovery hosts. The integration tests use
Restic 0.16.4 on Ubuntu 24.04 ARM64 and 0.18.1 on macOS. Run all commands as
the operator who owns the configuration. The server commands below assume
`make server-init` has created the layout.

1. Mount a dedicated network filesystem, for example at
   `/mnt/drogular-backups`. Use authenticated, encrypted transport such as
   SMB with encryption required. Configure the OS mount before the timer
   runs. Restrict access to the operator and verify exclusive file locking
   across clients. Keep one writer per repository.
2. Check the actual server and share with the OS mount tools. The wrapper
   rejects ordinary directories, filesystem root and symlink destinations.
   It checks the device across a run. It cannot establish the identity of
   a remote server or distinguish a network disk from another mounted disk.
3. Generate a unique repository password and escrow a copy in an independent
   password manager. Losing it prevents recovery. Keep network credentials,
   application secrets, the release version, tooling commit and matching
   Website lock separately. Never put these credentials in the export.
4. Save the settings and password in separate, non-linked, operator-owned
   files with mode 0600. The password file must be outside the backup mount.
   Use an absolute path. Restic reads its first line.

For a new repository only, generate the password without printing it.
The exclusive create below refuses to replace an existing key.

```sh
export LAYOUT=server
python3 - <<'PY'
import os, secrets
os.umask(0o077)
with open("/etc/drogular-hosting/restic.password", "x") as stream:
    print(secrets.token_urlsafe(48), file=stream)
PY
```

Create `/etc/drogular-hosting/offsite.json` with the following fields.
For local development use `.multisite/offsite.json`, omit `LAYOUT=server`
and use an absolute path to a separate private password file. For staging,
prefix the server settings path with `SERVER_ROOT`. The two absolute paths
inside the JSON always refer to real paths on the host.

```json
{
  "mount": "/mnt/drogular-backups",
  "name": "production",
  "password_file": "/etc/drogular-hosting/restic.password",
  "data": false
}
```

The stable name selects `<mount>/drogular-production` and the Restic host
filter. Choose a distinct lowercase DNS label per installation. Use the same
name when recovering. Keep the repository dedicated to this tooling.

```sh
chmod 600 /etc/drogular-hosting/offsite.json
make offsite-init
make offsite-backup
make offsite-list
make offsite-check
```

Initialization refuses an existing path. Skip initialization on recovery.
The repository stores [encrypted Restic snapshots](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html).
The local configuration snapshots, exports and recovery workspace remain
plaintext. Protect them with host permissions and encrypted disks. Encryption
does not prevent deletion by a compromised writer. Use independent storage
snapshots or immutable retention on the NAS where available.

## Capture and retention

With settings present, `make backup-watch COUNT=1` also sends the completed
local snapshot to the repository. The existing systemd backup timer runs
this command daily at 02:00 server time. Its service has a one-hour timeout.
Without settings it retains its local-only behavior. `make backup` always
creates only a local snapshot. `make offsite-backup` captures a fresh one
in temporary storage and does not rotate local files.

Each upload starts with a pending tag. The wrapper restores it to private
temporary storage without the Restic cache, runs restore verification,
checks the complete SHA-256 file manifest against the source, validates the
configuration and Website lock, then promotes the snapshot. Only verified
snapshots appear in `offsite-list`, newest first. Budget local space for
staging and reading back the full export. At rotation, a full repository
data check precedes removal of older verified IDs and pruning. Other tags
and hosts are excluded from the removal list. A failed operation may leave
pending snapshots or extra retained copies. Investigate before manual cleanup.

Check the remote repository periodically with `make offsite-check`. This
runs [Restic's full data check](https://restic.readthedocs.io/en/stable/045_working_with_repos.html).
Inspect the last scheduled run with `journalctl -u drogular-backup.service`.
A remote error fails the bounded job while preserving the newly written
local snapshot. Local dashboard backup age only measures local snapshots.
After an outage verify the mount, run a new capture and confirm the ID
appears in the list. Never initialize over a missing or damaged repository.

## Data scope

The bundled applications have no persistent data mounts. The default
captures the validated catalog, release pins, failure records and Website
lock. Format 2 includes validated domain assignments. Format 1 snapshots
remain readable with matching Website pins. The capture excludes host IPs,
activation state, secret contents, ACME accounts, TLS keys, user environment overrides,
Docker images, SQLite monitoring history and the Restic password.

For a consistent application export, explicitly enable `"data": true`.
Place only the completed export under
`/var/lib/drogular-hosting/volumes/export/` or `.multisite/volumes/export/`.
Use an application-native dump or stop writers and export to a separate
directory first. Finish publishing the export before capture. Keep it
unchanged throughout the job. Empty exports, links, special files and
detected changes fail capture. The fixture verifies regular file contents
and directory structure. This does not capture arbitrary Docker volumes,
ownership, ACLs, extended attributes or live database consistency.
An application with a database also needs an import procedure and
application-level validation. Record the dump time separately.

## Restore to a clean host

1. Stop schedulers and writers. Prepare the matching tooling checkout and
   Docker host. Mount the share and retrieve the original password and
   settings from independent storage. Run `make server-init` before placing
   settings. Recreate any private `hosting.env` overrides separately.
2. Select the newest usable **full** snapshot ID. A failed integrity check
   calls for investigation and a known-good copy. Preserve the affected
   repository. Use a matching checkout if Website lock validation fails.

```sh
export LAYOUT=server
make offsite-list
make offsite-check
export SNAPSHOT='<64-character verified ID>'
make dr-fetch
export BACKUP="/var/lib/drogular-hosting/recovery/$SNAPSHOT/config.json"
make restore-plan
```

3. Review all additions, replacements and removals. The fetch writes only
   to a new private recovery directory. The printed backup path also works
   for local and staged layouts. Keep that directory private and unmodified.
   Apply only the current plan's confirmation token. Restore does not replace
   credentials. Provision each declared secret from the independent store.

```sh
make restore CONFIRM='<reviewed plan token>'
# For each declared key, substitute the actual site and key.
make secret-set SITE=demo KEY=API_TOKEN_FILE
make secrets-check
```

4. If the fetch reports staged data, run `make dr-data`. It rechecks the
   manifest and publishes the export only when the destination is absent.
   Import the recovered export using the application's own tools. Preserve
   the export for comparison. Check sample records before reopening access.
5. For a fresh server with pins matching one release, use its exact version
   with bootstrap. For mixed pins or custom images, provision the matching
   images and use `make multi-up` with the restored catalog. Keep public
   traffic disabled until verification finishes.

```sh
make server-up VERSION=v0.5.0
make dr-verify
make server-health
```

The version above is the drill release. Bootstrap regenerates local TLS
on a fresh host. Final verification compares the configuration and export,
checks secret sources, container health, bundled site HTTPS endpoints and
running application image IDs against pinned digests. Tag-only deployments
cannot pass this final digest check. Validate custom endpoints separately.
The report includes seconds from the start of fetch to verification and
age of the recovered configuration snapshot. These measurements exclude
host provisioning and do not guarantee a recovery objective. Resume
schedulers after successful checks and protect or retire staging copies.

## Recover public domains

1. Keep external traffic disabled during recovery. Record the previous
   DNS records, TTL and fallback address. The plan lists `config/ingress.json`
   and the target domains, with `activate: false`. Restoring a 0.6 snapshot
   or a format 2 snapshot without an ingress file proposes removal of an
   existing assignment file. Review this before confirming. The original
   file is saved under `before-restore-*/config/` on changes.
2. Run `make ingress-plan LAYOUT=server` after restoring the configuration.
   Compare each hostname and origin with the intended catalog. Confirm
   local HTTPS and application health first. The restore command never
   changes DNS, requests certificates or starts a public listener.
3. On a replacement host, rerun `make server-init` to provision the private
   `/var/lib/drogular-hosting/acme` directory (0700). It is separate from
   Nginx mounts and the application export. Existing account and key files
   are left untouched. Plan fresh issuance on a clean host. If retaining an
   account is necessary, keep that material in independent protected storage.
   Never import the Pebble rehearsal credentials or its test trust root.
4. Set `VPS_IP` to the new public IPv4. Check the bind address separately
   with `BIND_IPV4` behind NAT. A stale record should fail these checks.
   Recheck after the operator updates DNS and old answers expire.

```sh
make ingress-monitor LAYOUT=server INGRESS_MONITOR=dns PUBLIC_IPV4="$VPS_IP"
make ingress-check LAYOUT=server PUBLIC_IPV4="$VPS_IP"
```

5. Public activation and automated server issuance are pending server
   integration. Once available, verify HTTP-01 on a preview name before
   requesting trusted certificates. Test each real hostname from another
   network with `make ingress-monitor INGRESS_MONITOR=public PUBLIC_IPV4="$VPS_IP"`
   using a matching local domain map. If verification fails, keep the old
   service available and restore the previous DNS records.

## Rehearsal

Run `make test-offsite` for repository tests and `make test-dr` on an
ARM64 Docker host with access to GitHub releases and GHCR. The local drill
uses two disposable roots, temporary loopback ports and a temporary directory
standing in for the mount. It installs v0.5.0, captures a synthetic export,
destroys the source stack, restores the configuration, provisions a fresh
test token and validates the data, both images and HTTPS. It also checks
domain mappings, repeat planning and exclusion of a synthetic ACME key.
With the native application images and matching `dist/images/images.txt`
available, `python3 -B tests/disaster.py --candidate` runs the two-root
rehearsal without fetching a published installation.

The Encrypted recovery drill workflow uses two fresh ARM64 VMs and transfers
only a synthetic Restic repository through a one-day Actions artifact.
The fixture password is public and deliberately restricted to test data.
The workflow uses a separate temporary filesystem on each runner. Test
real network locking, mount failures, storage capacity and recovery times
against the operator's disk before relying on it in production.
