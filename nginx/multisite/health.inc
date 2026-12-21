# The multi-site proxy only routes applications through their TLS hosts.
server {
    listen 127.0.0.1:8080;
    location = /healthz {
        access_log off;
        return 200 "ok\n";
    }
    location / { return 404; }
}
