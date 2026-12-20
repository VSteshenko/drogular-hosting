#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
mkdir -p .local-tls/server
chmod 700 .local-tls
chmod 755 .local-tls/server
cd .local-tls/server
if [ -s key.pem ] && [ -s cert.pem ] && openssl x509 -in cert.pem -checkend 86400 -noout >/dev/null; then
    exit 0
fi
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
    -days 30 -subj '/CN=drogular' -addext 'subjectAltName=DNS:drogular,DNS:localhost' \
    -addext 'basicConstraints=critical,CA:FALSE' -addext 'extendedKeyUsage=serverAuth' \
    -out cert.pem.new -keyout key.pem.new
# Nginx runs under a separate UID. Only the private parent is accessible on the host.
chmod 644 cert.pem.new key.pem.new
mv key.pem.new key.pem
mv cert.pem.new cert.pem
