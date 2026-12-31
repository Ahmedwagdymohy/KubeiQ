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

# set_var FILE KEY VALUE: replace KEY in an env file, or append it
set_var() {
  local tmp="$1.tmp"
  [ -f "$1" ] || : >"$1"
  awk -v k="$2" -v v="$3" 'BEGIN { done = 0 }
    index($0, k "=") == 1 { print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }' "$1" >"$tmp"
  mv "$tmp" "$1"
}

need() { command -v "$1" >/dev/null 2>&1 || fail "$1 is required${2:+: $2}"; }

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
  printf '%s' "$1" | grep -Eq '^[a-z][a-z0-9-]{1,28}[a-z0-9]$' ||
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

# seal FILE: encrypt a finished archive when a passphrase file is configured. Prints the result.
seal() {
  local pass
  pass="$(cloud KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE)"
  if [ -z "$pass" ]; then
    printf '%s' "$1"
    return
  fi
  [ -r "$pass" ] || fail "Cannot read the backup passphrase file $pass"
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass "file:$pass" -in "$1" -out "$1.enc"
  rm -f "$1"
  printf '%s' "$1.enc"
}

# unseal FILE DIR: the plain archive of a backup, decrypted into DIR when needed. Prints its path.
unseal() {
  case "$1" in
    *.enc)
      local pass
      pass="$(cloud KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE)"
      [ -r "$pass" ] || fail "$1 is encrypted. Set KUBEIQ_CLOUD_BACKUP_PASSPHRASE_FILE to read it"
      openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$pass" -in "$1" -out "$2/backup.tar.gz" ||
        fail "Could not decrypt $1: wrong passphrase, or the file is damaged"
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
