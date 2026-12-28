"""Generate dedicated public listeners for the multi-site Nginx container."""
import re

from ingress_check import valid_ip

HTTP, HTTPS = 9081, 9443


def ports(address=None, *, ephemeral=False):
    """Overlay for an explicit server address or a loopback-only rehearsal."""
    if address is not None and not valid_ip(address):
        raise ValueError("Expected a specific non-loopback IPv4 bind address")
    ip = address or "127.0.0.1"
    http, https = (0, 0) if ephemeral else (18080, 18443)
    bindings = [(ip, 80 if address else http, HTTP),
                (ip, 443 if address else https, HTTPS)]
    if address:
        bindings.extend([("127.0.0.1", 80, 8081), ("127.0.0.1", 443, 8443)])
    else:
        bindings.extend([("127.0.0.1", 0, 8081), ("127.0.0.1", 0, 8443)])
    return "services:\n  nginx:\n    ports: !override\n" + "".join(
        f'      - "{host}:{port}:{target}"\n' for host, port, target in bindings)


def routes(catalog, domains, certified, *, pebble=False, server=False):
    # Inputs have passed sites.load and ingress.mappings.
    prefix = "public/" if pebble or server else ""
    http_port = f"(:80|:{HTTP})?" if pebble else "(:80)?"
    blocks = [f"""server {{
    listen {HTTP} default_server;
    return 404;
}}
server {{
    listen {HTTPS} ssl default_server;
    ssl_reject_handshake on;
    return 404;
}}
"""]
    for name, host in sorted(domains.items()):
        site = catalog[name]
        ready = name in certified
        fallback = f"308 https://{host}$request_uri" if ready else "404"
        pattern = re.escape(host)
        blocks.append(f"""server {{
    listen {HTTP};
    server_name {host};
    if ($http_host !~* ^{pattern}{http_port}$) {{ return 400; }}
    location ~ ^/[.]well-known/acme-challenge/[A-Za-z0-9_-]+$ {{
        root /etc/nginx/sites/acme;
        default_type text/plain;
        try_files $uri =404;
    }}
    location /.well-known/acme-challenge/ {{ return 404; }}
    location / {{ return {fallback}; }}
}}
""")
        if not ready:
            continue
        extra = ("    include /etc/nginx/local/mini-store.inc;\n"
                 if site.get("target") == "mini-store" else "")
        blocks.append(f"""server {{
    listen {HTTPS} ssl;
    server_name {host};
    ssl_certificate /etc/nginx/tls/{prefix}{name}/cert.pem;
    ssl_certificate_key /etc/nginx/tls/{prefix}{name}/key.pem;
    if ($ssl_server_name !~* ^{pattern}$) {{ return 421; }}
    if ($http_host !~* ^{pattern}(:443)?$) {{ return 421; }}
    set $backend {name}:{site['port']};
    location = /healthz {{ return 404; }}
    include /etc/nginx/conf.d/proxy.inc;
{extra}}}
""")
    return "\n".join(blocks)
