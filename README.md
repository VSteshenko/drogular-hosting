# drogular-hosting

## 0.2 · Drogular Website

Nginx proxies requests to `website:8080` on the Compose network. Only
Nginx publishes a host port, bound to IPv4 loopback. TLS and public ingress
are disabled.

### Getting started

Install GNU Make, Docker Engine, Docker Compose with support for `--wait`,
and curl. Run commands from the hosting repository root.

The examples use the local image `drogular-website:e2c`. If it is missing,
check out Drogular Website in `../drogular-website` and run
`make build-website`. This builds the Website target from the sibling
repository's Dockerfile and replaces the local tag. Building requires
network access. An existing image needs no source checkout.

```sh
make validate
make up
curl -fsS http://127.0.0.1:8090/healthz
curl -fsS http://127.0.0.1:8090/ | grep '<title>'
```

Open [Drogular Website](http://127.0.0.1:8090/). The `/healthz` endpoint
checks Nginx only. Compose waits for the application's internal
`/health/ready` check before starting Nginx. The proxy returns 404 for
`/health` and `/__drogular` and their subpaths.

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
| `make test` | Test all three example environments regardless of `ENV`. |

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
Nginx syntax, loopback bindings and HTTP responses, verifies Nginx production limits
and restart policy, then removes each test stack.
