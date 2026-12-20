# Sourced by smoke.sh. Only operate on the temporary project it created.
integration() (
    set -eu
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT

    fail() {
        echo "$environment $path: $*" >&2
        exit 1
    }

    request() {
        path=$1
        status=$(curl -sS --max-time 8 -D "$work/headers" -o "$work/body" \
            -w '%{http_code}' "$url$path") || fail "request failed"
        case " $2 " in
            *" $status "*) ;;
            *) fail "expected HTTP $2, got $status" ;;
        esac
        grep -iq '^X-Content-Type-Options: nosniff' "$work/headers" || fail "missing nosniff"
        grep -iq '^Referrer-Policy: strict-origin-when-cross-origin' "$work/headers" || fail "missing referrer policy"
    }

    contains() {
        grep -Fq -- "$1" "$work/body" || fail "missing content: $1"
    }

    page() {
        request "$1" 200
        contains "lang=\"$2\""
        contains "$3"
        if grep -Eq '@(content|include)' "$work/body"; then
            fail "unrendered template directive"
        fi
    }

    asset() {
        request "/assets/$1" 200
        grep -Eiq "^Content-Type: ($2)(;|[[:space:]])" "$work/headers" || fail "unexpected MIME type"
        compose exec -T website cat "public/$1" | cmp - "$work/body" || fail "asset bytes differ"
    }

    page / en 'Build the web.'
    page /de de 'Bleib bei C++'
    page /about en '<footer'
    page /de/about de 'Unsere Grundsätze'
    page /examples en 'Mini Store'
    page /de/examples de 'Live-Demo folgt'
    page /releases en 'v0.27.1'
    page /de/releases de 'v0.27.1'
    page /docs/v0.27.1 en 'docs-article'
    page /docs/v0.27.1/architecture/health-readiness en 'Health and Readiness'
    page /docs/v0.27.1/getting-started/components en 'language-cpp'
    page /de/docs/v0.27.1/getting-started/components de '/de/docs/v0.27.1'
    page '/docs/v0.27.1/search?q=components' en 'docs-result'
    contains 'Components'

    asset site-0.1.css text/css
    asset theme-0.1.js '(application|text)/javascript'
    asset docs-0.1.css text/css
    asset docs-0.1.js '(application|text)/javascript'
    asset icon-192.png image/png

    for missing in /missing-website-page /assets/missing.css \
        /docs/v0.27.1/getting-started/does-not-exist /docs/v0.0.0/getting-started/components \
        /health /health/ready /__drogular/diagnostics; do
        request "$missing" 404
    done
    echo "$environment HTTP checks passed"

    # Exercise an actual outage without restarting the proxy.
    proxy=$(compose ps -q nginx)
    compose stop website
    request /healthz 200
    contains ok
    request / '502 504'
    compose up -d --no-deps --force-recreate --wait --wait-timeout 45 website
    test "$(compose ps -q nginx)" = "$proxy" || fail "proxy replaced during recovery"
    # Allow Docker DNS cache entries to expire after recreation.
    for attempt in 1 2 3 4 5 6 7 8; do
        if curl -fs --max-time 3 "$url/" -o "$work/body" && grep -Fq '<title>Drogular' "$work/body"; then
            break
        fi
        sleep 1
    done
    page / en 'Build the web.'
    compose restart nginx
    compose up -d --no-recreate --wait --wait-timeout 45 nginx
    url="http://$(compose port nginx 8080)"
    request /healthz 200
    page /de de 'Bleib bei C++'
    echo "$environment recovery checks passed"
)
