# drogular-hosting

## 0.1 · Stage A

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
