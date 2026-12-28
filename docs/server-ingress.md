# Public ingress on a Linux server (0.7 development)

The server path is under test. The loopback rehearsal uses real Docker
services and Pebble. Public DNS, Let's Encrypt issuance, reboot and
off-host reachability still need a VPS drill. Use a disposable preview
hostname before planning a traffic cutover.

## Start privately

Use the [server operator guide](operations.md) to start the multi-site
stack. Keep the updated tooling checkout available even when the pinned
application release is older. Use the same server root and Docker context
throughout. For an existing 0.6 layout, rerun `make server-init` to create
`/var/lib/drogular-hosting/acme` with mode 0700. This preserves existing
sites. Install dig, curl and OpenSSL. The operator needs access to a local
Docker engine and the pinned lego image.

```sh
export LAYOUT=server
make server-init
make ingress-status
make monitor
```

With a fresh installation, add the mappings to
`/etc/drogular-hosting/ingress.json`. Use a name you control. Check existing
DNS records before assigning it. The example keeps Mini Store private.

```json
{"domains":{"website":"preview.drogular.org"}}
```

The layout, bootstrap and ingress plans show configured domains. An install
or restore never opts a private host into publication. Keep the old service
available during DNS changes. Configure an A record for the public IPv4,
check for unexpected AAAA records and allow TCP 80 and 443 on the intended
interface. Behind NAT forward those ports to the bind address.

## Select the certificate authority

Create a private operator-owned `/etc/drogular-hosting/acme.json` (0600).
Replace both example addresses and the contact. Set `accept_tos` to true
only after reviewing and accepting the CA terms. The example cannot issue.

```json
{
  "ca": "staging",
  "email": "operator@example.org",
  "accept_tos": false,
  "public_ipv4": "192.0.2.10",
  "bind_ipv4": "10.0.0.10"
}
```

For direct attachment set both addresses to the server's public IPv4.
Bindings to wildcard and loopback addresses are rejected. The tooling
selects the [ACME endpoint](https://letsencrypt.org/docs/acme-protocol-updates/)
by CA name. For staging, supply a PEM bundle of the applicable
[Let's Encrypt staging roots](https://letsencrypt.org/docs/staging-environment/)
in `/etc/drogular-hosting/staging-roots.pem`. Keep that trust scoped to the
drill. Staging certificates will fail ordinary browser verification.

## Activate explicitly

```sh
make ingress-plan
make ingress-check
make ingress-challenge
make ingress-status
```

The challenge command changes the running stack. It checks DNS, Docker
mappings and bind availability, validates Compose and Nginx, then adds a
separate pair of Nginx listeners on the specified interface. Only HTTP-01
token files are served there until issuance succeeds. Local routes remain
on loopback. A mapped Mini Store gets the public origin and may restart.
Verify TCP reachability from an independent network. A host-side probe
alone cannot verify firewall or NAT forwarding.

```sh
make tls-issue
make tls-status
make ingress-monitor
make tls-history
make server-health
```

`make ingress-enable` combines challenge setup and issuance. Running it
again with the same active configuration verifies the existing deployment.
After a failed initial order the challenge listener remains available for
retry. Use `make ingress-disable` to close it. After a successful staging
drill, disable ingress, change the CA to `production`, check DNS again
and repeat the activation sequence. Production uses system trust.
From a separate host use a matching local map and run
`make ingress-monitor LAYOUT=local INGRESS_MONITOR=public PUBLIC_IPV4="$VPS_IP"`.

## Operation and rollback

- The generated overlay is `/var/lib/drogular-hosting/ingress.yaml`. Keep it
  with the generated stack. Do not edit it manually. To change domains,
  addresses or CA, disable ingress first, edit the settings, then rerun the
  checks. The command can recreate containers. Use a maintenance window.
- A changed overlay, public Nginx routes, proxy settings or health include
  triggers `ingress.routes_changed` in server monitoring and blocks
  regeneration, updates and renewal. This compares files on disk with the
  current checkout. It cannot prove which configuration workers have loaded.
  If metadata is unreadable, status can fail outright. Save the files for
  investigation and use `make ingress-disable` with the original project
  and server root. This command uses the private Compose files even when
  the public overlay is corrupt. Verify the listeners before reactivation.
- `make ingress-disable` reconciles the private Compose stack, removes
  the overlay and drops the serving certificate bundle. It preserves
  mappings, deployment pins, the journal and separate per-CA lego stores.
  Do not disable and reissue repeatedly. Each activation can place new orders.
  If a disable command fails, check actual port bindings and close external
  access at the firewall before repairing the stack.
- The existing `drogular-tls.timer` runs `make server-tls` twice daily.
  The same deployment lock serializes ingress changes, updates and renewal.
  The operator can run `make tls-renew` separately. The public threshold
  is 30 days. Only the disposable Pebble drill supports forced renewal.
  A failed rotation restores the previous link and Nginx configuration
  and tries to reload and verify them. Inspect both TLS status and the
  journal after an error.
- The server monitor follows activation and disablement without a restart.
  Restart an already running pre-upgrade monitor once to load the new code.
  Server mode checks the bind address with the public hostname. It compares
  DNS against the expected public address and reads the server ACME journal.
  Staging uses its own CA bundle. Public checks from another network remain
  a release requirement.
- Application updates verify the local and mapped HTTPS paths before
  accepting a candidate. Restore refuses configuration changes while
  ingress is active. Follow the [recovery checklist](disaster-recovery.md#recover-public-domains).
  The ACME account, CA settings, private keys and activation overlay stay
  outside configuration backups.

## Disposable test

Run `make test-server-ingress` with the local Website and Mini Store images
available. It uses a temporary server layout, its own project and random
loopback ports. Pebble is limited to disposable roots and test projects.
No public CA contact, systemd installation or DNS changes are required.
