#!/usr/bin/env bash
# Shared by every command in deploy/cloud. One KubeiQ per customer (ADR 0085): its own database,
# its own keys, its own address. Nothing of a customer is kept in this repository: everything
# lives under KUBEIQ_CLOUD_HOME (default ~/.kubeiq-cloud).
#
#   cloud.env                 how this host works: target, domain, version, limits
#   tenants/<name>/tenant.env what a customer runs: address, version, state (no secrets)
#   tenants/<name>/secrets.env database password, encryption key, master key (mode 600)
#   backups/<name>/           database dumps with the keys that read them
#   edge/                     the one proxy of a Compose host: a site file per customer
#
# Runs with bash 3.2 (macOS) and newer.
set -euo pipefail
umask 077

CLOUD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$CLOUD_DIR/../.." && pwd)"
CLOUD_HOME="${KUBEIQ_CLOUD_HOME:-$HOME/.kubeiq-cloud}"
CLOUD_ENV="$CLOUD_HOME/cloud.env"

say() { printf '\033[36m==>\033[0m %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
warn() { printf '\033[33mnote:\033[0m %s\n' "$*" >&2; }
fail() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

# random N: letters and digits only, so the value needs no quoting in a URL or an env file
random() {
  local out=""
  while [ "${#out}" -lt "$1" ]; do
    out="$out$(openssl rand -base64 48 | LC_ALL=C tr -dc 'A-Za-z0-9')"
  done
  printf '%s' "${out:0:$1}"
}

# get_var FILE KEY: the value of KEY in an env file (empty when unset)
get_var() { sed -n "s/^$2=//p" "$1" 2>/dev/null | tail -n 1; }

# set_var FILE KEY VALUE: replace KEY in an env file, or append it. The value is written as it
# is (awk -v would read "\n" in it as a new line, and a new line is a new setting), and one
# with a line break in it is refused.
set_var() {
  local tmp="$1.tmp"
  case "$3" in *$'\n'* | *$'\r'*) fail "A value for $2 may not contain a line break" ;; esac
  [ -f "$1" ] || : >"$1"
  KQ_KEY="$2" KQ_VALUE="$3" awk 'BEGIN { k = ENVIRON["KQ_KEY"]; v = ENVIRON["KQ_VALUE"]; done = 0 }
    index($0, k "=") == 1 { print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }' "$1" >"$tmp"
  mv "$tmp" "$1"
}

need() { command -v "$1" >/dev/null 2>&1 || fail "$1 is required${2:+: $2}"; }

# at_exit COMMAND: run when this command ends, however it ends. One trap for everything, so a
# later hook never replaces an earlier one.
_EXIT_HOOKS=""
at_exit() { _EXIT_HOOKS="$1"$'\n'"$_EXIT_HOOKS"; }
_run_exit_hooks() {
  local code=$?
  set +e
  eval "$_EXIT_HOOKS"
  # Scratch folders hold database dumps and keys: none outlives the command that made it.
  rm -rf "$CLOUD_HOME/tmp/$$-"* 2>/dev/null
  exit "$code"
}
trap _run_exit_hooks EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# scratch: a private folder for this command, under KUBEIQ_CLOUD_HOME (mode 700), removed at exit
# even when it was made inside $(...): the name carries this command's process ID.
scratch() {
  mkdir -p "$CLOUD_HOME/tmp" && chmod 700 "$CLOUD_HOME/tmp" && mktemp -d "$CLOUD_HOME/tmp/$$-XXXXXX"
}

VERSION_RE='^[A-Za-z0-9][A-Za-z0-9_.-]{0,60}$'
HOST_RE='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$'

# These match the whole value, not a line of it: grep would accept a second line of anything.
check_version() {
  [[ "$1" =~ $VERSION_RE ]] || fail "'$1' is not a version"
}

# check_host NAME: a full DNS name in lower case. Goes into the proxy's configuration as it is.
check_host() {
  { [ "${#1}" -le 253 ] && [[ "$1" =~ $HOST_RE ]]; } ||
    fail "'$1' is not a usable address: a full DNS name in lower case, such as acme.example.com"
}

# ---------- This host ----------

# cloud KEY [DEFAULT]: a setting of this host. The environment wins over cloud.env.
cloud() {
  local value
  value="$(eval "printf '%s' \"\${$1:-}\"")"
  [ -n "$value" ] || value="$(get_var "$CLOUD_ENV" "$1")"
  printf '%s' "${value:-${2:-}}"
}

load_cloud() {
  [ -f "$CLOUD_ENV" ] || fail "This host is not set up. Run: $CLOUD_DIR/setup-host"
  TARGET="$(cloud KUBEIQ_CLOUD_TARGET compose)"
  DOMAIN="$(cloud KUBEIQ_CLOUD_DOMAIN)"
  [ -n "$DOMAIN" ] || fail "KUBEIQ_CLOUD_DOMAIN is not set in $CLOUD_ENV"
  case "$TARGET" in
    compose | kubernetes) ;;
    *) fail "KUBEIQ_CLOUD_TARGET is '$TARGET'. Use compose or kubernetes" ;;
  esac
  # shellcheck source=/dev/null
  . "$CLOUD_DIR/target-$TARGET.sh"
}

# ---------- Customers ----------

RESERVED=" www api app admin edge status mail smtp ftp docs blog help support billing cloud kubeiq login auth sso static cdn test demo staging internal root system "

# check_name NAME: a DNS label that is also safe in a path, a container name and a namespace
check_name() {
  [[ "$1" =~ ^[a-z][a-z0-9-]{1,28}[a-z0-9]$ ]] ||
    fail "'$1' is not a usable name: 3 to 30 of a-z, 0-9 and -, starting with a letter"
  case "$1" in *--*) fail "'$1' is not a usable name: no double hyphen" ;; esac
  case "$RESERVED" in *" $1 "*) fail "'$1' is reserved. Choose another name" ;; esac
}

tenant_dir() { printf '%s/tenants/%s' "$CLOUD_HOME" "$1"; }
tenant_env() { printf '%s/tenant.env' "$(tenant_dir "$1")"; }
tenant_secrets() { printf '%s/secrets.env' "$(tenant_dir "$1")"; }
tenant() { get_var "$(tenant_env "$1")" "$2"; }
exists() { [ -f "$(tenant_env "$1")" ]; }

# use_tenant NAME: fail unless it exists
use_tenant() {
  [ -n "${1:-}" ] || fail "Which customer? Give the name (see list-tenants)"
  check_name "$1"
  exists "$1" || fail "There is no customer '$1' on this host (see list-tenants)"
}

tenant_names() {
  [ -d "$CLOUD_HOME/tenants" ] || return 0
  local dir
  for dir in "$CLOUD_HOME"/tenants/*/; do
    [ -f "${dir}tenant.env" ] && basename "$dir"
  done
  return 0
}

now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
stamp() { date -u +%Y%m%dT%H%M%SZ; }

# confirm_name NAME GIVEN WHAT: destructive commands need the name typed, or passed as --confirm
confirm_name() {
  local typed="$2"
  if [ -z "$typed" ]; then
    [ -t 0 ] || fail "Refusing to $3 without a confirmation. Pass --confirm $1"
    printf 'Type the name of the customer to %s: ' "$3"
    read -r typed
  fi
  [ "$typed" = "$1" ] || fail "'$typed' is not '$1'. Nothing was changed"
}

# ---------- Backups ----------

backup_dir() { printf '%s/backups/%s' "$CLOUD_HOME" "$1"; }

# backups_sealed: the passphrase file is there, or plain backups were allowed on purpose.
# A backup holds the customer's master key, encryption key and database password.
backups_sealed() {
  local pass
  pass="$(cloud KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE)"
  if [ -n "$pass" ]; then
    [ -r "$pass" ] && [ -s "$pass" ] && return 0
    warn "Cannot read the backup passphrase file $pass, or it is empty"
    return 1
  fi
  [ "$(cloud KUBEIQ_CLOUD_ALLOW_PLAIN_BACKUPS)" = true ] && return 0
  warn "Backups are not encrypted, and they hold each customer's keys. Set KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE in $CLOUD_ENV (see the operator runbook), or KUBEIQ_CLOUD_ALLOW_PLAIN_BACKUPS=true on a test host"
  return 1
}

# seal FILE: encrypt a finished archive. Prints the result. Returns 1 and leaves no archive
# behind when anything fails: never a path to a file that is not a whole backup.
seal() {
  local pass
  backups_sealed || return 1
  pass="$(cloud KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE)"
  if [ -z "$pass" ]; then
    printf '%s' "$1"
    return 0
  fi
  if ! openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass "file:$pass" -in "$1" -out "$1.enc"; then
    rm -f "$1.enc" "$1"
    warn "Could not encrypt the backup"
    return 1
  fi
  # Only now: the encrypted copy is complete.
  rm -f "$1"
  printf '%s' "$1.enc"
}

# unseal FILE DIR: the plain archive of a backup, decrypted into DIR when needed. Prints its
# path. Returns 1 when it cannot be read.
unseal() {
  case "$1" in
    *.enc)
      local pass
      pass="$(cloud KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE)"
      if [ -z "$pass" ] || [ ! -r "$pass" ]; then
        warn "$1 is encrypted. Set KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE to read it"
        return 1
      fi
      if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$pass" -in "$1" -out "$2/backup.tar.gz"; then
        warn "Could not decrypt $1: wrong passphrase, or the file is damaged"
        return 1
      fi
      printf '%s' "$2/backup.tar.gz"
      ;;
    *) printf '%s' "$1" ;;
  esac
}

# prune_backups NAME: keep the newest KUBEIQ_CLOUD_BACKUP_KEEP archives (default 14)
prune_backups() {
  local keep dir
  keep="$(cloud KUBEIQ_CLOUD_BACKUP_KEEP 14)"
  dir="$(backup_dir "$1")"
  [ -d "$dir" ] || return 0
  # Names sort by time. "final-" archives of deleted customers are never pruned here.
  ls -1 "$dir" | grep -E "^$1-[0-9]{8}T[0-9]{6}Z\.tar\.gz(\.enc)?$" | sort -r | tail -n "+$((keep + 1))" |
    while read -r old; do rm -f "$dir/$old"; done
  # What a restore replaced: the newest 3 are enough to undo a mistake.
  ls -1 "$dir" | grep -E "^before-restore-$1-[0-9]{8}T[0-9]{6}Z\.tar\.gz(\.enc)?$" | sort -r | tail -n +4 |
    while read -r old; do rm -f "$dir/$old"; done
}

# alert TEXT: tell the operator, when KUBEIQ_CLOUD_ALERT_WEBHOOK is set (Slack-compatible JSON)
alert() {
  local hook
  hook="$(cloud KUBEIQ_CLOUD_ALERT_WEBHOOK)"
  [ -n "$hook" ] || return 0
  local text
  text="$(printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr '\n' ' ')"
  curl -fsS -m 10 -H 'Content-Type: application/json' -d "{\"text\":\"$text\"}" "$hook" >/dev/null 2>&1 ||
    warn "The alert webhook did not take the message"
}

# ---------- What must hold before a customer's KubeiQ is reachable ----------

# hosted_or_reason NAME: prints nothing when the running KubeiQ is in hosted mode, else why not.
# Sets ABOUT_VERSION.
ABOUT_VERSION=""
hosted_or_reason() {
  local about
  if ! about="$(t_python "$1" "$ABOUT_PY" 2>/dev/null)"; then
    printf 'KubeiQ runs but does not answer its own API (%s)' "$(t_logs_hint "$1")"
    return 0
  fi
  ABOUT_VERSION="${about%% *}"
  [ "${about##* }" = true ] && return 0
  if [ "$(cloud KUBEIQ_CLOUD_ALLOW_UNHARDENED)" = true ]; then
    warn "KubeiQ $ABOUT_VERSION has no hosted mode. Allowed by KUBEIQ_CLOUD_ALLOW_UNHARDENED: for tests only, never a customer"
    return 0
  fi
  printf 'KubeiQ %s has no hosted mode (KUBEIQ_HOSTED), so it is not safe to host' "$ABOUT_VERSION"
}

# egress_or_reason NAME: prints nothing when the customer's KubeiQ cannot reach private
# addresses, else why. Asked from inside the customer's own container: the honest test.
egress_or_reason() {
  local found
  found="$(t_egress "$1")"
  [ "$found" = closed ] && return 0
  if [ "$(cloud KUBEIQ_CLOUD_ALLOW_OPEN_EGRESS)" = true ]; then
    warn "$1 can reach private addresses ($found). Allowed by KUBEIQ_CLOUD_ALLOW_OPEN_EGRESS: for tests only, never a customer"
    return 0
  fi
  printf 'its network is open to private addresses (%s). %s' "$found" "$(t_egress_fix)"
}

# ---- Restoring: the loaded database takes the live one's place ----
# Both targets keep the data in a database "kubeiq"; a restore loads "kubeiq_restore" beside it.

_db_oid() { _psql "$1" -At -c "SELECT oid FROM pg_database WHERE datname = '$2'" </dev/null 2>/dev/null | tr -d '[:space:]'; }

# swap_databases NAME [closed]: two renames, with nobody connected. Returns 1 with the customer
# back on what it had, unless "kubeiq" is now the very database that was loaded. With "closed"
# the restored database accepts no connection yet (see open_database).
swap_databases() {
  local name="$1" oid
  oid="$(_db_oid "$name" kubeiq_restore || true)"
  [ -n "$oid" ] || return 1
  if { [ "${2:-}" != closed ] || _psql "$name" -c "ALTER DATABASE kubeiq_restore WITH ALLOW_CONNECTIONS false" </dev/null >/dev/null; } &&
    _psql "$name" \
      -c "DROP DATABASE IF EXISTS kubeiq_before_restore WITH (FORCE)" \
      -c "ALTER DATABASE kubeiq WITH ALLOW_CONNECTIONS false" \
      -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('kubeiq', 'kubeiq_restore') AND pid <> pg_backend_pid()" \
      -c "ALTER DATABASE kubeiq RENAME TO kubeiq_before_restore" \
      -c "ALTER DATABASE kubeiq_restore RENAME TO kubeiq" </dev/null >/dev/null &&
    [ "$(_db_oid "$name" kubeiq)" = "$oid" ]; then
    RESTORED_OID="$oid"
    return 0
  fi
  swap_back "$name"
  return 1
}

# swap_back NAME: after a swap that stopped half way, "kubeiq" is what the customer had, and open.
swap_back() {
  if [ -z "$(_db_oid "$1" kubeiq)" ] && [ -n "$(_db_oid "$1" kubeiq_before_restore)" ]; then
    _psql "$1" -c "ALTER DATABASE kubeiq_before_restore RENAME TO kubeiq" </dev/null >/dev/null ||
      warn "Could not put the database of $1 back. In its Postgres: ALTER DATABASE kubeiq_before_restore RENAME TO kubeiq"
  fi
  open_database "$1" || warn "Could not open the database of $1 again. In its Postgres: ALTER DATABASE kubeiq WITH ALLOW_CONNECTIONS true"
}

open_database() { _psql "$1" -c "ALTER DATABASE kubeiq WITH ALLOW_CONNECTIONS true" </dev/null >/dev/null; }

# restored NAME: the database KubeiQ runs on is the one swap_databases put there
restored() { [ -n "${RESTORED_OID:-}" ] && [ "$(_db_oid "$1" kubeiq)" = "$RESTORED_OID" ]; }

# guard NAME [WHAT TO DO]: both, for a KubeiQ that just started. On a failure it is stopped again and the
# command ends: a customer is never left running in the open.
guard() {
  local why
  why="$(hosted_or_reason "$1")"
  [ -n "$why" ] || why="$(egress_or_reason "$1")"
  [ -z "$why" ] && return 0
  # A customer still being set up stays "provisioning": the same command continues it later.
  if [ "$(tenant "$1" TENANT_STATUS)" != provisioning ]; then
    set_var "$(tenant_env "$1")" TENANT_STATUS suspended
    set_var "$(tenant_env "$1")" TENANT_SUSPENDED "$(now) stopped by deploy/cloud: $why"
  fi
  t_suspend "$1" >/dev/null 2>&1 || warn "Could not stop $1: stop it by hand"
  alert "KubeiQ Cloud: $1 was stopped: $why"
  fail "$1: $why. It was stopped. ${2:-Fix the cause, then: resume-tenant $1}"
}

# The first admin of a new KubeiQ, created inside its own container: the master key never leaves
# it and is never on a command line. Reads KUBEIQ_FIRST_ADMIN, prints "password=<one-time>".
BOOTSTRAP_PY='
import json, os, sys, urllib.request, urllib.error
body = json.dumps({"username": os.environ["KUBEIQ_FIRST_ADMIN"], "role": "admin"}).encode()
call = urllib.request.Request(
    "http://127.0.0.1:8000/api/v1/users", data=body, method="POST",
    headers={"Authorization": "Bearer " + os.environ["KUBEIQ_MASTER_KEY"], "Content-Type": "application/json"},
)
try:
    with urllib.request.urlopen(call, timeout=20) as answer:
        print("password=" + json.load(answer)["password"])
except urllib.error.HTTPError as exc:
    sys.exit("KubeiQ answered %s: %s" % (exc.code, exc.read().decode()[:300]))
'

# What a running KubeiQ says about itself, asked inside its container. Prints "version hosted".
ABOUT_PY='
import json, os, urllib.request
def get(path):
    call = urllib.request.Request("http://127.0.0.1:8000" + path, headers={"Authorization": "Bearer " + os.environ["KUBEIQ_MASTER_KEY"]})
    with urllib.request.urlopen(call, timeout=20) as answer:
        return json.load(answer)
print(get("/api/v1/settings/about")["version"], str(get("/api/v1/auth/me").get("hosted", False)).lower())
'
