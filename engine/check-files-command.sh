#!/usr/bin/env bash
# The `ferryman` command, end to end (#425): run from the API image against a running compose
# stack, with a real API key and the demo database's real connections. Nothing here is stood in
# for: a connection's check connects, a pipeline's pre-flight reads the source.
#
#   docker compose up -d --build db demo-db migrate api worker scheduler web
#   engine/check-files-command.sh
#
# COMPOSE names the compose command (the e2e job adds its second file); FILES_API the API as this
# machine reaches it. It makes two connections and a pipeline of its own, named for this run, and
# deletes them again.
#
# --prune is checked only with FILES_CHECK_PRUNE=1, on a stack nothing else is using (the e2e
# job's): it is applied to an export of everything less this run's objects, and whatever another
# client made between that export and the apply's own plan would be deleted with them. Without
# it this run's objects are deleted one by one, by their ids.
set -euo pipefail

cd "$(dirname "$0")/.."

read -r -a compose <<<"${COMPOSE:-docker compose}"
api=${FILES_API:-http://localhost:5180/api}
email=${E2E_ADMIN_EMAIL:-admin@ferryman.dev}
password=${E2E_ADMIN_PASSWORD:-password123}
demo_password=${E2E_DEMO_PASSWORD:-demo}

run=$(date +%s)$$
src="files_check_${run}_src"
dst="files_check_${run}_dst"
pipeline="files_check_${run}"
work=$(mktemp -d)
jar="$work/cookies"
files="$work/files"
all="$work/all"
key_id=""
fail=0

as_admin() {
  curl -sS -b "$jar" -c "$jar" -H 'X-Requested-With: XMLHttpRequest' -H 'Content-Type: application/json' "$@"
}

cleanup() {
  if [ -n "$key_id" ]; then
    as_admin -o /dev/null -X DELETE "$api/api-keys/$key_id" || true
  fi
  rm -rf "$work"
}
trap cleanup EXIT

# The command, as the guide runs it: from the API image, the files mounted, the key and each
# secret passed by name from this shell's environment.
ferryman() {
  "${compose[@]}" run --rm --no-deps -T \
    --user "$(id -u):$(id -g)" \
    -e FERRYMAN_URL=http://api:8000 \
    -e FERRYMAN_API_KEY \
    -e "FILES_CHECK_${run}_SRC__PASSWORD" \
    -e "FILES_CHECK_${run}_DST__PASSWORD" \
    -v "$work:/work" \
    api ferryman "$@"
}

# expect <what> <exit code> <text the output holds> -- <command...>
expect() {
  local what=$1 want=$2 holds=$3 got=0 out
  shift 4
  out=$("$@" 2>&1) || got=$?
  if [ "$got" != "$want" ]; then
    echo "FAIL $what: exit $got, wanted $want"
    echo "$out" | sed 's/^/    /'
    fail=1
  elif [ -n "$holds" ] && ! grep -qF -- "$holds" <<<"$out"; then
    echo "FAIL $what: the output does not hold: $holds"
    echo "$out" | sed 's/^/    /'
    fail=1
  else
    echo "ok   $what"
  fi
}

# One field of one object, as the API has it: <connections|pipelines> <name> <field>.
stored() {
  curl -sS -H "Authorization: Bearer $FERRYMAN_API_KEY" "$api/$1" |
    python3 -c 'import json, sys
rows = [r for r in json.load(sys.stdin) if r["name"] == sys.argv[1]]
print(rows[0][sys.argv[2]] if rows else "(none)")' "$2" "$3"
}

# One object deleted by its id: <connections|pipelines> <name>.
remove() {
  curl -sS -o /dev/null -X DELETE -H "Authorization: Bearer $FERRYMAN_API_KEY" "$api/$1/$(stored "$1" "$2" id)"
}

is() {
  local what=$1 want=$2 got=$3
  if [ "$got" = "$want" ]; then
    echo "ok   $what"
  else
    echo "FAIL $what: $got, wanted $want"
    fail=1
  fi
}

as_admin -o /dev/null -f -d "{\"email\": \"$email\", \"password\": \"$password\"}" "$api/auth/login"
permissions='"connections:view","connections:create","connections:update","connections:delete","connections:use",
  "pipelines:view","pipelines:create","pipelines:update","pipelines:delete","pipelines:operate","runs:view"'
made=$(as_admin -f -d "{\"name\": \"files-check-$run\", \"permissions\": [$permissions], \"expires_in_days\": 1}" "$api/api-keys")
key_id=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])' <<<"$made")
FERRYMAN_API_KEY=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])' <<<"$made")
export FERRYMAN_API_KEY
export "FILES_CHECK_${run}_SRC__PASSWORD=$demo_password"
export "FILES_CHECK_${run}_DST__PASSWORD=$demo_password"

mkdir -p "$files"
connection() {
  cat <<EOF
apiVersion: ferryman/v1
kind: Connection
name: $1
spec:
  roles:
  - $2
  connector: postgres
  config:
    host: ${4:-demo-db}
    port: 5432
    dbname: demo
    schema: $3
    sslmode: disable
    user: postgres
    password:
      env: $(tr '[:lower:]' '[:upper:]' <<<"$1")__PASSWORD
EOF
}
pipeline() {
  cat <<EOF
apiVersion: ferryman/v1
kind: Pipeline
name: $pipeline
spec:
  source: $src
  destination: $dst
  stream: $1
  read_strategy: FULL_LOAD
  write_mode: MERGE
  delete_strategy: IGNORE
  primary_key_columns:
  - id
  target_config:
    table: $pipeline
$2  schedule_type: MANUAL
EOF
}
connection "$src" source src >"$files/src.yaml"
connection "$dst" destination dst >"$files/dst.yaml"
pipeline demo_customers "" >"$files/pipeline.yaml"

expect "a plan of new files says what it would make" 2 "create     Pipeline $pipeline" -- ferryman plan /work/files
expect "apply without a terminal needs --yes" 1 "pass --yes" -- ferryman apply /work/files
is "nothing was made without --yes" "(none)" "$(stored connections "$src" id)"
expect "apply makes the connections, then the pipeline" 0 "created    Pipeline $pipeline" -- ferryman apply --yes /work/files
is "the source's secret is stored, not its value" "kv:" "$(stored connections "$src" config | grep -o "kv:" | head -1)"
expect "a plan of what was applied has nothing to do" 0 "0 to create, 0 to update" -- ferryman plan /work/files

expect "an export writes every object" 0 "connections/$src.yaml" -- ferryman export /work/all
expect "a plan of what was exported has nothing to do" 0 "0 unmanaged" -- ferryman plan /work/all

pipeline demo_customers "  max_retries: 5
" >"$files/pipeline.yaml"
expect "a plan of an edit lists it" 2 "max_retries: 3 -> 5" -- ferryman plan /work/files
expect "apply saves the edit" 0 "updated    Pipeline $pipeline" -- ferryman apply --yes /work/files
is "the edit is in the deployment" 5 "$(stored pipelines "$pipeline" max_retries)"

connection "$src" source src no-such-host.invalid >"$files/src.yaml"
expect "a connection that does not connect is not saved" 1 "its check failed" -- ferryman apply --yes --allow-restarts /work/files
is "the connection is as it was" demo-db "$(stored connections "$src" server)"
connection "$src" source src >"$files/src.yaml"

before=$(stored pipelines "$pipeline" id)
pipeline demo_orders "  max_retries: 5
" >"$files/pipeline.yaml"
expect "a pipeline that must be replaced is refused" 1 "pass --replace" -- ferryman apply --yes /work/files
is "the pipeline was not replaced" "$before" "$(stored pipelines "$pipeline" id)"
expect "with --replace it is deleted and made again" 0 "replaced   Pipeline $pipeline" -- ferryman apply --yes --replace /work/files
is "the pipeline reads the other table" demo_orders "$(stored pipelines "$pipeline" stream)"

if [ "${FILES_CHECK_PRUNE:-}" = 1 ]; then
  # Everything but this run's pipeline and destination, so that --prune deletes those two. The
  # source stays among the files, since --prune refuses to run on none, which is what a fresh
  # stack would leave. Safe only where nobody else is making objects meanwhile.
  rm -rf "$all"
  expect "an export for the prune" 0 "connections/$src.yaml" -- ferryman export /work/all
  rm "$all/connections/$dst.yaml" "$all/pipelines/$pipeline.yaml"
  expect "without --prune what no file has is left" 0 "Nothing to apply." -- ferryman apply --yes /work/all
  is "the pipeline is still there" demo_orders "$(stored pipelines "$pipeline" stream)"
  expect "with --prune it is deleted, pipeline first" 0 "deleted    Connection $dst" -- ferryman apply --yes --prune /work/all
  is "the source, which has a file, is left" "$src" "$(stored connections "$src" name)"
  remove connections "$src"
else
  echo "skip --prune: set FILES_CHECK_PRUNE=1 on a stack nothing else is using"
  for object in "pipelines $pipeline" "connections $src" "connections $dst"; do
    read -r kind name <<<"$object"
    remove "$kind" "$name"
  done
fi
is "the pipeline is gone" "(none)" "$(stored pipelines "$pipeline" id)"
is "its connections are gone" "(none)(none)" "$(stored connections "$src" id)$(stored connections "$dst" id)"

exit "$fail"
