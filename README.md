# drogular-hosting

## 0.1.0 · Hosting infrastructure

See the [changelog](CHANGELOG.md) for release details.

This local Docker Compose setup lets you test the Nginx configuration.
Nginx listens on the host's IPv4 loopback address only. TLS and public
access are disabled. Drogular Website integration is planned for 0.2.

### Getting started

Install GNU Make, Docker Engine, Docker Compose with support for `--wait`, and curl.
Run these commands from the repository root. Run `make down` before testing
if the local stack is still running.

```sh
make validate
make up
curl -i http://127.0.0.1:8090/healthz
```

Expect HTTP 200 with `ok` in the response body. This endpoint checks
Nginx only. All other paths, including `/`, return HTTP 404.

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
| `make logs` | Print the last 100 Nginx log lines. |
| `make validate` | Check Compose syntax and run `nginx -t` in a temporary container. |
| `make test` | Test all three example environments regardless of `ENV`. |

Validation requires Docker Engine and may create the project network.
Use `make restart` after editing mounted Nginx files.

### Configuration

To override the defaults, copy `.env.example` to `.env` and edit the file.

- `HTTP_PORT` sets the host port (default `8090`). If you change it,
  update the port in the curl command above.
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

The production stack binds to loopback only. Public ingress, TLS and
application routing are outside version 0.1.0. All three stacks mount the same
Nginx files. Use a separate checkout on a production host.

The initial limits are 0.5 CPU, 128 MiB of memory and 64 PIDs. Review
them under representative load before serving traffic. Docker restarts
the container on exit unless manually stopped. An unhealthy status alone
does not trigger a restart.

### Nginx configuration

All environments set request and connection timeouts and send
`X-Content-Type-Options` and `Referrer-Policy` even on error responses.

Keep process settings and shared HTTP directives in `nginx/nginx.conf`.
Nginx loads server blocks from `nginx/conf.d/*.conf`. The directory mount
replaces the image's bundled configuration. Keep `default.conf` as the
only default server on container port 8080 so the health check continues
to work.

### Smoke tests

With ports 8090, 8091 and 8092 free, run `make test`. The script starts
temporary Compose projects in sequence using the example files, checks
Nginx syntax, loopback bindings and HTTP responses, verifies production resource limits
and restart policy, then removes each test stack.
