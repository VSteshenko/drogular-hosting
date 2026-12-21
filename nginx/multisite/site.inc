    listen 8443 ssl;
    ssl_certificate /etc/nginx/tls/cert.pem;
    ssl_certificate_key /etc/nginx/tls/key.pem;
    location = /healthz { return 404; }
    include /etc/nginx/conf.d/proxy.inc;
