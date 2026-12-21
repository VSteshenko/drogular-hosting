    client_max_body_size 32k;
    proxy_hide_header Access-Control-Allow-Origin;
    proxy_hide_header Cache-Control;
    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy strict-origin-when-cross-origin always;
    add_header X-Robots-Tag "noindex, nofollow" always;
    add_header Cache-Control "no-store, private" always;

    # Only the demo needs the public framework UI and interaction assets.
    location ^~ /__drogular/assets/ {
        proxy_pass http://$backend;
    }
