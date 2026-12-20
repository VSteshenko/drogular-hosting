# drogular-hosting

## 0.1 · Stage B

This local Docker Compose setup lets you test the Nginx configuration.
Nginx listens on the host's IPv4 loopback address only. TLS and public
access are disabled. Drogular Website integration is planned for 0.2.

### Getting started

Install Docker Engine, Docker Compose with support for `--wait`, and curl.
Run these commands from the repository root.

```sh
docker compose config -q
docker compose up -d --wait
docker compose exec -T nginx nginx -t
curl -i http://127.0.0.1:8090/healthz
```

Expect HTTP 200 with `ok` in the response body. This endpoint checks
Nginx only. All other paths, including `/`, return HTTP 404.

### Configuration

To override the defaults, copy `.env.example` to `.env` and edit the file.

- `HTTP_PORT` sets the host port (default `8090`). If you change it,
  update the port in the curl command above.
- `NGINX_IMAGE` selects the container image (default `nginx:stable-alpine`).
  For reproducible deployments, pin the image by digest. The image must
  include the `nginx` user and `wget`.

After changing the configuration, run `docker compose up -d --force-recreate --wait`.

### Diagnostics and shutdown

```sh
docker compose ps
docker compose logs --tail 100 nginx
docker compose down
```

### Local staging environment

To run a second instance alongside the default local stack, copy
`.env.staging.example` to `.env.staging`. The staging file sets a separate
Compose project name and publishes port 8091 on IPv4 loopback. Both
instances share the same Nginx configuration on disk. Shell variables
override values from either env file.

```sh
docker compose --env-file .env.staging config -q
docker compose --env-file .env.staging up -d --wait
curl -i http://127.0.0.1:8091/healthz
docker compose --env-file .env.staging down
```

Use the same `--env-file` for every staging command. Keep local overrides
in the ignored files `.env` and `.env.staging`. Commit only example values.

### Nginx configuration

Keep process settings and shared HTTP directives in `nginx/nginx.conf`.
Nginx loads server blocks from `nginx/conf.d/*.conf`. The directory mount
replaces the image's bundled configuration. Keep `default.conf` as the
only default server on container port 8080 so the health check continues
to work.

Validate edits before recreating either instance.

```sh
docker compose run --rm --no-deps --entrypoint nginx nginx -t
```

### Smoke tests

With ports 8090 and 8091 free, run `sh tests/smoke.sh`. The script starts
temporary Compose projects in sequence using the example files, checks
Nginx syntax, loopback bindings and HTTP responses, then removes each
test stack.
