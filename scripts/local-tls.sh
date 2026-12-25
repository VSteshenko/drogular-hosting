#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
case "${1:-server}" in
    server)
        dir=.local-tls/server
        mkdir -p "$dir"
        chmod 700 .local-tls
        name=drogular
        san=DNS:drogular,DNS:localhost
        ;;
    multisite)
        root=${MULTI_DIR:-.multisite}
        dir="$root/tls"
        mkdir -p "$dir"
        name=$(head -n 1 "$root/hosts")
        san=$(sed 's/^/DNS:/' "$root/hosts" | paste -sd ',' -)
        ;;
    *) exit 2 ;;
esac
chmod 755 "$dir"
cd "$dir"
if [ -s key.pem ] && [ -s cert.pem ] &&
   openssl x509 -in cert.pem -checkend "${2:-86400}" -noout >/dev/null &&
   [ "$(openssl x509 -in cert.pem -noout -ext subjectAltName | tail -1 | tr -d ' ')" = "$san" ]; then
    exit 0
fi
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
    -days 30 -subj "/CN=$name" -addext "subjectAltName=$san" \
    -addext 'basicConstraints=critical,CA:FALSE' -addext 'extendedKeyUsage=serverAuth' \
    -out cert.pem.new -keyout key.pem.new
# Nginx runs under a separate UID. Only the private parent is accessible on the host.
chmod 644 cert.pem.new key.pem.new
mv key.pem.new key.pem
mv cert.pem.new cert.pem
