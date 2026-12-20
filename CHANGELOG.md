# Changelog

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
