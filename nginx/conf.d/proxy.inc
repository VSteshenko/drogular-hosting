    location ~* ^/(health|__drogular)(/|$) {
        return 404;
    }

    resolver 127.0.0.11 valid=5s ipv6=off;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host "";
    proxy_set_header X-Forwarded-Port "";
    proxy_set_header Forwarded "";
    proxy_connect_timeout 3s;
    proxy_read_timeout 30s;
    proxy_hide_header X-Content-Type-Options;
    proxy_hide_header Referrer-Policy;

    location / {
        proxy_pass http://$backend;
    }
