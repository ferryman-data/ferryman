#!/usr/bin/env bash
# The chart, installed for real (#427): the four images built from this tree, on a kind cluster
# with a Postgres of its own. It checks what rendering can't: the migration hook finishes before
# anything starts, the seed makes a sign-in, every probe turns ready, the web container reaches
# the API in its pod, and an upgrade migrates again and restarts what reads a changed setting.
#
#   deploy/helm/check-chart.sh
#
# Needs docker, kind, kubectl and helm. It makes a cluster named for this run and deletes it.
set -euo pipefail

cd "$(dirname "$0")/../.."

cluster="ferryman-chart-$$"
context="kind-$cluster"
chart=deploy/helm/ferryman
work=$(mktemp -d)
jar="$work/cookies"
forward=""
fail=0

k() { kubectl --context "$context" "$@"; }
h() { helm --kube-context "$context" "$@"; }

cleanup() {
  if [ -n "$forward" ]; then kill "$forward" 2>/dev/null || true; fi
  kind delete cluster --name "$cluster" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

# What the cluster held, when something stops the script: the pods, their events and their logs.
report() {
  k get pods,jobs -o wide || true
  k get events --sort-by=.lastTimestamp | tail -n 40 || true
  for pod in $(k get pods -o name); do
    echo "--- $pod"
    k logs "$pod" --all-containers --tail=60 || true
  done
}
trap 'report' ERR

check() {
  local name=$1 want=$2 got=$3
  if [[ "$got" == *"$want"* ]]; then
    echo "ok   $name"
  else
    echo "FAIL $name: wanted '$want', got '$got'"
    fail=1
  fi
}

# Tagged as the chart names them, under a registry that doesn't exist: the cluster can only
# run what is loaded into it here, never a published image. CHART_CHECK_IMAGES_BUILT=1 says the
# four are already built under these names (CI builds them from its layer cache).
if [ -z "${CHART_CHECK_IMAGES_BUILT:-}" ]; then
  for image in api worker scheduler; do
    docker build -q -f "engine/Dockerfile.$image" -t "check.invalid/ferryman-$image:check" engine
  done
  docker build -q --target web -t check.invalid/ferryman-web:check web
fi

kind create cluster --name "$cluster" --wait 120s
kind load docker-image --name "$cluster" \
  check.invalid/ferryman-api:check check.invalid/ferryman-worker:check \
  check.invalid/ferryman-scheduler:check check.invalid/ferryman-web:check

k apply -f "$chart/ci/postgres.yaml"
k wait --for=condition=Ready pod/postgres --timeout=180s

password=$(openssl rand -hex 16)
k create secret generic ferryman \
  --from-literal=FERRYMAN_DB_URL=postgresql://postgres:check@postgres:5432/ferryman \
  --from-literal=FERRYMAN_SECRET_KEY="$(openssl rand 32 | base64 | tr '+/' '-_')" \
  --from-literal=FERRYMAN_API_SESSION_SECRET="$(openssl rand -hex 32)"
k create secret generic ferryman-seed \
  --from-literal=FERRYMAN_SEED_EMAIL=admin@example.com \
  --from-literal=FERRYMAN_SEED_PASSWORD="$password"

values=(
  --set existingSecret=ferryman
  --set seed.existingSecret=ferryman-seed
  --set image.registry=check.invalid
  --set image.tag=check
  --set worker.replicas=2
  # The check signs in over plain http, through a port-forward.
  --set-string config.FERRYMAN_API_SESSION_HTTPS_ONLY=false
  # Moved, so the probes are seen to follow it.
  --set-string config.FERRYMAN_OPS_PORT=9120
  --set-string api.config.FERRYMAN_OIDC_NAME=check
)

h install ferryman "$chart" "${values[@]}" --wait --timeout 5m

check "the migration finished" "1" "$(k get job ferryman-migrate -o jsonpath='{.status.succeeded}')"
check "the seed made the admin" "created admin@example.com" "$(k logs job/ferryman-seed)"
check "two workers are ready" "2" "$(k get deployment ferryman-worker -o jsonpath='{.status.readyReplicas}')"
check "the scheduler is ready" "1" "$(k get deployment ferryman-scheduler -o jsonpath='{.status.readyReplicas}')"

k port-forward service/ferryman 18080:80 >/dev/null &
forward=$!
for _ in $(seq 1 30); do
  if curl -sf -o /dev/null http://127.0.0.1:18080/; then break; fi
  sleep 1
done

check "the web container serves the app" '<div id="root">' "$(curl -sS http://127.0.0.1:18080/pipelines)"
check "the web container reaches the API" "200" "$(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:18080/api/readyz)"
check "the seeded admin signs in" "200" "$(curl -sS -o /dev/null -w '%{http_code}' -c "$jar" \
  -H 'X-Requested-With: XMLHttpRequest' -H 'Content-Type: application/json' \
  -d "{\"email\": \"admin@example.com\", \"password\": \"$password\"}" http://127.0.0.1:18080/api/auth/login)"
check "the API trusts its own pod's proxy" "127.0.0.1" "$(k exec deployment/ferryman-api -c api -- printenv FERRYMAN_TRUSTED_PROXIES)"
check "the API reads its own settings" "check" "$(k exec deployment/ferryman-api -c api -- printenv FERRYMAN_OIDC_NAME)"
check "the workers are not given them" "none" "$(k exec deployment/ferryman-worker -- printenv FERRYMAN_OIDC_NAME || echo none)"
check "the session holds" "admin@example.com" "$(curl -sS -b "$jar" http://127.0.0.1:18080/api/me)"

# An upgrade: the migration runs again, a changed setting restarts the processes that read it,
# and the seed, which is the install's alone, does not run a second time.
before=$(k get deployment ferryman-worker -o jsonpath='{.spec.template.metadata.annotations.checksum/config}')
seeded=$(k get job ferryman-seed -o jsonpath='{.metadata.uid}')
h upgrade ferryman "$chart" "${values[@]}" --set-string config.FERRYMAN_RUN_TIMEOUT_SECONDS=3600 --wait --timeout 5m
after=$(k get deployment ferryman-worker -o jsonpath='{.spec.template.metadata.annotations.checksum/config}')
if [ "$before" != "$after" ]; then echo "ok   a changed setting restarts the workers"; else echo "FAIL a changed setting left the workers as they were"; fail=1; fi
check "the upgrade migrated" "1" "$(k get job ferryman-migrate -o jsonpath='{.status.succeeded}')"
check "the seed ran once" "$seeded" "$(k get job ferryman-seed -o jsonpath='{.metadata.uid}')"
check "the setting is in the map every process reads" "3600" "$(k get configmap ferryman -o jsonpath='{.data.FERRYMAN_RUN_TIMEOUT_SECONDS}')"

if [ "$fail" != 0 ]; then report; fi
exit "$fail"
