#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

tag="ferryman-web:check-$$"
net="ferryman-web-check-$$"
up="$net-upstream"
web="$net-web"
down="$net-down"
body=$(mktemp)
fail=0

cleanup() {
  rm -f "$body"
  docker rm -f "$web" "$up" "$down" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  docker rmi "$tag" >/dev/null 2>&1 || true
}
trap cleanup EXIT

check() {
  local name=$1 want=$2 got=$3
  if [[ "$got" == *"$want"* ]]; then
    echo "ok   $name"
  else
    echo "FAIL $name: wanted '$want', got '$got'"
    fail=1
  fi
}

docker build --target web -t "$tag" .
docker network create "$net" >/dev/null

docker run -d --name "$up" --network "$net" python:3.12-slim python -c '
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = ("upstream saw " + self.path).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        took = len(self.rfile.read(int(self.headers["Content-Length"])))
        body = ("upstream took " + str(took)).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
http.server.HTTPServer(("0.0.0.0", 8000), H).serve_forever()
' >/dev/null

docker run -d --name "$web" --network "$net" -e API_UPSTREAM="http://$up:8000" -p 127.0.0.1::8080 "$tag" >/dev/null

port=$(docker port "$web" 8080/tcp | head -1 | sed 's/.*://')
base="http://127.0.0.1:$port"

ready=0
for _ in $(seq 1 60); do
  if curl -s "$base/api/health" | grep -q "upstream saw"; then
    ready=1
    break
  fi
  sleep 1
done
if [[ $ready != 1 ]]; then
  echo "FAIL web and upstream never became ready"
  docker logs "$web" 2>&1 | tail -5
  docker logs "$up" 2>&1 | tail -5
  exit 1
fi

check "api prefix is stripped" "upstream saw /health" "$(curl -s "$base/api/health")"
check "api query string is kept" "upstream saw /runs?limit=5" "$(curl -s "$base/api/runs?limit=5")"
# The provider's answer to a single sign-on: its code and state reach the API and stay out of
# this image's access log, which keeps every other query.
check "the sso callback keeps its query" "upstream saw /auth/sso/callback?code=the-code&state=the-state" "$(curl -s "$base/api/auth/sso/callback?code=the-code&state=the-state")"
logged=$(docker logs "$web" 2>&1)
check "the sso callback is logged" '"GET /api/auth/sso/callback HTTP/1.1" 200' "$logged"
check "the sso callback's code is not logged" "none" "$(grep -c 'the-code' <<<"$logged" | sed 's/^0$/none/' || true)"
check "any other query is logged" '"GET /api/runs?limit=5 HTTP/1.1" 200' "$logged"
check "deep link serves the SPA" '<div id="root">' "$(curl -s "$base/pipelines/abc")"
check "bare API path is not proxied" '<div id="root">' "$(curl -s "$base/pipelines")"
check "missing asset is a 404" "404" "$(curl -s -o /dev/null -w '%{http_code}' "$base/assets/nope.js")"
check "index is not cached" "no-cache" "$(curl -sI "$base/" | tr -d '\r' | grep -i '^cache-control' || true)"
# Every page and file the image serves itself carries the security headers (#302), a 404 too;
# what the API answers is the API's to mark.
for path in / /pipelines/abc /favicon.svg /assets/nope.js; do
  headers=$(curl -sI "$base$path" | tr -d '\r')
  check "$path names only the app in its policy" "content-security-policy: default-src 'self'; script-src 'self'; style-src 'self';" "$(grep -i '^content-security-policy' <<<"$headers" | tr '[:upper:]' '[:lower:]' || true)"
  check "$path can't be framed" "frame-ancestors 'none'" "$(grep -i '^content-security-policy' <<<"$headers" || true)"
  check "$path sends X-Frame-Options" "DENY" "$(grep -i '^x-frame-options' <<<"$headers" || true)"
  check "$path sends nosniff" "nosniff" "$(grep -i '^x-content-type-options' <<<"$headers" || true)"
  check "$path sends no referrer" "no-referrer" "$(grep -i '^referrer-policy' <<<"$headers" || true)"
done
check "index is still not cached" "no-cache" "$(curl -sI "$base/" | tr -d '\r' | grep -i '^cache-control' || true)"
check "the API's answers get no policy from the proxy" "none" "$(curl -sI "$base/api/health" | tr -d '\r' | grep -ci '^content-security-policy' | sed 's/^0$/none/' || true)"
# The largest job, 50 steps of 100,000 characters, each of up to four bytes, and what is around them.
head -c 21000000 /dev/zero | tr '\0' 'a' >"$body"
check "a large job reaches the API" "upstream took 21000000" "$(curl -s --data-binary "@$body" "$base/api/jobs")"
# The same image in front of an API that is down (a port nothing listens on).
docker run -d --name "$down" -e API_UPSTREAM="http://127.0.0.1:9" -p 127.0.0.1::8080 "$tag" >/dev/null
down_base="http://127.0.0.1:$(docker port "$down" 8080/tcp | head -1 | sed 's/.*://')"
for _ in $(seq 1 60); do
  curl -s -o /dev/null "$down_base/" && break
  sleep 1
done
check "the API being down is a 502" "502" "$(curl -s -o /dev/null -w '%{http_code}' "$down_base/api/health")"
curl -s -o /dev/null "$down_base/api/auth/sso/callback?code=late-code&state=late-state"
logged=$(docker logs "$down" 2>&1)
check "the API being down is in the error log" "/api/health" "$(grep '\[error\]' <<<"$logged" || true)"
check "the sso callback's code is in no log then either" "none" "$(grep -c 'late-code' <<<"$logged" | sed 's/^0$/none/' || true)"
uid=$(docker exec "$web" id -u)
check "runs unprivileged" "ok" "$([[ "$uid" != 0 ]] && echo ok || echo "uid $uid")"

exit $fail
