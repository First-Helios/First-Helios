#!/usr/bin/env bash
# The cutover checks for the `web` service (ADR-0031 D4, step 2): run on the host
# before the tunnel's route moves to it, and again after.
#
#   bash infra/nginx/check.sh                         # http://127.0.0.1:8081
#   bash infra/nginx/check.sh http://127.0.0.1:18081
#
# Read-only. The rate-limit check sends 40 requests at once as a documentation
# address (CF-Connecting-IP 203.0.113.7), so only that address is limited.
set -uo pipefail

BASE=${1:-http://127.0.0.1:8081}
FAILED=0
pass() { printf 'ok    %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; FAILED=1; }

# status PATH -> the HTTP status of a GET
status() { curl -s -o /dev/null -w '%{http_code}' "$BASE$1"; }
# header PATH NAME -> that response header's value
header() { curl -s -D - -o /dev/null "$BASE$1" | tr -d '\r' | awk -v n="$(tr 'A-Z' 'a-z' <<<"$2")" -F': ' 'tolower($1)==n {print $2}'; }
expect() { # expect LABEL ACTUAL WANTED
  if [ "$2" = "$3" ]; then pass "$1"; else fail "$1 (got '$2', want '$3')"; fi
}

# Static files: only the page, css/, js/ and vendor/.
expect "/ is 200" "$(status /)" 200
expect "/index.html is 200" "$(status /index.html)" 200
expect "/ revalidates" "$(header / Cache-Control)" no-cache
expect "/ sends nosniff" "$(header / X-Content-Type-Options)" nosniff
expect "/ sends Referrer-Policy" "$(header / Referrer-Policy)" strict-origin-when-cross-origin
for path in /css/site.css /js/main.js; do
  expect "$path is 200, no-cache" "$(status "$path") $(header "$path" Cache-Control)" "200 no-cache"
done
vendor=$(curl -s "$BASE/" | grep -o 'vendor/[^"]*\.css' | head -1)
expect "/$vendor is cached a day" "$(status "/$vendor") $(header "/$vendor" Cache-Control)" \
  "200 public, max-age=86400"

for path in /README.md /dev_server.py /.git/config /css/ /tests/ /css/%2e%2e/.git/config /favicon.ico; do
  expect "$path is 404" "$(status "$path")" 404
done

# Another Host gets no answer at all (curl: empty reply).
curl -s -o /dev/null -H 'Host: evil.example' "$BASE/"
expect "a foreign Host is dropped" "$?" 52

# The API through the proxy.
expect "/healthz is 200" "$(status /healthz)" 200
expect "/readyz is 200" "$(status /readyz)" 200
expect "/v1/venues is 200" "$(status '/v1/venues?limit=1')" 200
[ -n "$(header '/v1/venues?limit=1' ETag)" ] && pass "/v1 keeps the API's ETag" || fail "/v1 keeps the API's ETag"
expect "/v1 keeps the API's Cache-Control" "$(header '/v1/venues?limit=1' Cache-Control)" "public, no-cache"
rid=$(header /readyz X-Request-ID)
[[ $rid =~ ^[0-9a-f]{32}$ ]] && pass "X-Request-ID is nginx's request id" || fail "X-Request-ID ($rid)"
expect "an API 404 is the API's body" \
  "$(curl -s "$BASE/v1/venues/999999999999" | grep -o '"code":"not_found"')" '"code":"not_found"'

# The limiter: 40 at once from one address overflow /v1/'s queue (burst 20).
out=$(mktemp)
for _ in $(seq 40); do
  curl -s -o /dev/null -w '%{http_code}\n' -H 'CF-Connecting-IP: 203.0.113.7' "$BASE/v1/venues?limit=1" >>"$out" &
done
wait
limited=$(grep -c '^429$' "$out")
rm -f "$out"
[ "$limited" -gt 0 ] && pass "40 at once from one address: $limited got 429" || fail "40 at once got no 429"
body=$(for _ in $(seq 30); do curl -s -H 'CF-Connecting-IP: 203.0.113.7' "$BASE/v1/venues?limit=1" & done; wait)
grep -q '"code":"rate_limited","trace_id":"[0-9a-f]\{32\}"' <<<"$body" \
  && pass "a 429 is the uniform body with code rate_limited" || fail "429 body"
expect "another address is not limited meanwhile" \
  "$(curl -s -o /dev/null -w '%{http_code}' -H 'CF-Connecting-IP: 203.0.113.8' "$BASE/v1/venues?limit=1")" 200

[ "$FAILED" = 0 ] && echo "all checks passed" || { echo "some checks FAILED"; exit 1; }
