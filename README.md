# drogular-hosting

## 0.3 · Local multi-site hosting

Nginx proxies requests to `website:8080` on the Compose network. Only
Nginx publishes a host port, bound to IPv4 loopback. Public ingress is disabled. A separate local stack supports HTTPS.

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

### Two sites on one Nginx instance

The optional multi-site stack runs two applications built from the same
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
| [Website](https://website.localhost/) | `website:8080` | default |
| [Mini Store](https://store.localhost/demo) | `mini-store:8083` | store |

Only Nginx joins both networks. It binds to 127.0.0.1 on ports 80 and 443.
Mini Store requires an exact HTTPS origin without a custom port. Keep
both ports free for `make multi-up`. Run `make multi-down` to remove this
stack. Demo sessions are in memory and disappear when the store stops.

The self-signed certificate covers both names. Browsers may show a trust
warning. To verify the sites without system DNS or trust changes, run

```sh
curl --noproxy '*' --cacert .local-tls/multisite/cert.pem --resolve website.localhost:443:127.0.0.1 https://website.localhost/
curl --noproxy '*' --cacert .local-tls/multisite/cert.pem --resolve store.localhost:443:127.0.0.1 https://store.localhost/demo
```

`make test-multisite` runs on random loopback ports in a temporary project.
It checks host routing, redirects, diagnostics, demo assets, POST origins
and the availability of each site while the other application is stopped.
It removes the temporary project on exit. The shared proxy rules live in
`nginx/conf.d/proxy.inc`. The virtual hosts live in `nginx/multisite/`.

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

To update Website, edit the commit in `website.lock`, update the tag in
`compose.yaml` and the three env examples using `make website-image`, then
run `make verify-website` and `make test`. Review any existing env overrides,
including the old `drogular-website:e2c` tag, before running `make up`.
The build refuses to replace a different local image at the same tag.
To roll back, set `WEBSITE_IMAGE` to the previous image and run `make up`.

### Make commands

Run `make` to see the available commands and selected environment file.
Commands target the local stack by default. Add `ENV=staging` to select
the staging stack. Use `ENV=production` for the production stack.

| Command | Action |
| --- | --- |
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
