#!/usr/bin/env bash
# The Compose target: one small VM, a set of containers per customer, one edge proxy (Caddy) that
# gets a certificate for every customer's address. Sourced by lib.sh; see target-kubernetes.sh
# for the same functions on a cluster.

EDGE_DIR="$CLOUD_HOME/edge"

# Every docker call of deploy/cloud goes through here: to the Docker that setup-host saw, never
# to whatever "docker context use" or DOCKER_HOST points at today. These commands delete
# volumes; on the wrong machine that is somebody else's data.
docker() {
  local context
  context="$(cloud KUBEIQ_CLOUD_DOCKER_CONTEXT)"
  if [ -n "$context" ]; then
    command docker --context "$context" "$@"
  else
    command docker "$@"
  fi
}

t_requirements() {
  local expected found
  need docker "https://docs.docker.com/get-docker/"
  docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 is required (docker compose)"
  found="$(docker info --format '{{.ID}}' 2>/dev/null)" || fail "Docker is not running"
  expected="$(get_var "$CLOUD_ENV" KUBEIQ_CLOUD_DOCKER_ID)"
  if [ -z "$expected" ]; then
    [ "${SETTING_UP:-}" = yes ] || fail "This host was set up before the Docker check existed. Run: $CLOUD_DIR/setup-host"
  elif [ "$found" != "$expected" ]; then
    fail "This is not the Docker that setup-host saw (it has ID $found, the customers are on $expected). Nothing was done. Check 'docker context show' and DOCKER_HOST; after moving to a new host on purpose, run: $CLOUD_DIR/setup-host --adopt-docker"
  fi
}

# Remember which Docker holds the customers. Called by setup-host only.
t_remember_host() {
  local found context="" expected
  if [ -z "${DOCKER_HOST:-}" ]; then
    context="$(cloud KUBEIQ_CLOUD_DOCKER_CONTEXT)"
    [ -n "$context" ] || context="$(command docker context show 2>/dev/null || true)"
  fi
  set_var "$CLOUD_ENV" KUBEIQ_CLOUD_DOCKER_CONTEXT "$context"
  found="$(docker info --format '{{.ID}}' 2>/dev/null)" || fail "Docker is not running"
  [ -n "$found" ] || fail "Docker did not say which daemon it is"
  expected="$(get_var "$CLOUD_ENV" KUBEIQ_CLOUD_DOCKER_ID)"
  if [ -n "$expected" ] && [ "$found" != "$expected" ] && [ "${ADOPT_DOCKER:-}" != yes ]; then
    fail "The customers of this folder are on another Docker (ID $expected); this one is $found. Nothing was changed. To move to this Docker on purpose: setup-host --adopt-docker"
  fi
  set_var "$CLOUD_ENV" KUBEIQ_CLOUD_DOCKER_ID "$found"
}

_edge() {
  KUBEIQ_EDGE_IMAGE="$(cloud KUBEIQ_EDGE_IMAGE caddy:2.10-alpine)" \
    KUBEIQ_CLOUD_BIND="$(cloud KUBEIQ_CLOUD_BIND 0.0.0.0)" \
    KUBEIQ_CLOUD_HTTP_PORT="$(cloud KUBEIQ_CLOUD_HTTP_PORT 80)" \
    KUBEIQ_CLOUD_HTTPS_PORT="$(cloud KUBEIQ_CLOUD_HTTPS_PORT 443)" \
    docker compose -f "$CLOUD_DIR/compose/edge.yml" "$@"
}

# _compose NAME ...: docker compose for one customer, with its settings and secrets
_compose() {
  local name="$1" dir
  shift
  dir="$(tenant_dir "$name")"
  TENANT="$name" TENANT_DIR="$dir" \
    TENANT_URL="$(t_url "$name")" \
    KUBEIQ_BACKEND_IMAGE="$(cloud KUBEIQ_BACKEND_IMAGE ghcr.io/ahmedwagdymohy/kubeiq-backend)" \
    KUBEIQ_FRONTEND_IMAGE="$(cloud KUBEIQ_FRONTEND_IMAGE ghcr.io/ahmedwagdymohy/kubeiq-frontend)" \
    KUBEIQ_POSTGRES_IMAGE="$(cloud KUBEIQ_POSTGRES_IMAGE postgres:17-alpine)" \
    docker compose --env-file "$dir/tenant.env" --env-file "$dir/secrets.env" \
    -f "$CLOUD_DIR/compose/tenant.yml" "$@"
}

t_url() {
  local port
  port="$(cloud KUBEIQ_CLOUD_HTTPS_PORT 443)"
  if [ "$port" = 443 ]; then
    printf 'https://%s' "$(tenant "$1" TENANT_HOST)"
  else
    printf 'https://%s:%s' "$(tenant "$1" TENANT_HOST)" "$port"
  fi
}

# The proxy's own configuration: what every customer's site shares. Sites are one file each.
_write_caddyfile() {
  local email
  email="$(cloud KUBEIQ_CLOUD_ACME_EMAIL)"
  mkdir -p "$EDGE_DIR/sites"
  {
    printf '# Written by deploy/cloud/setup-host. Edit there, not here.\n{\n'
    [ -n "$email" ] && printf '\temail %s\n' "$email"
    cat <<'CADDY'
	admin localhost:2019
}

# One customer's KubeiQ: the same routes as deploy/Caddyfile, to that customer's containers only.
(kubeiq) {
	# The map of a large cluster is megabytes of repetitive JSON. Exact path: not a stream.
	handle /api/v1/map {
		encode zstd gzip
		reverse_proxy {args[0]}-backend:8000
	}
	handle /api/* {
		# Progress is streamed (SSE) and the Agent holds a WebSocket open: flush at once.
		reverse_proxy {args[0]}-backend:8000 {
			flush_interval -1
		}
	}
	handle /healthz {
		reverse_proxy {args[0]}-backend:8000
	}
	handle {
		encode zstd gzip
		reverse_proxy {args[0]}-frontend:3000
	}
	header {
		Strict-Transport-Security "max-age=31536000"
		X-Content-Type-Options nosniff
		?Referrer-Policy strict-origin-when-cross-origin
		X-Frame-Options DENY
		-Server
	}
}

import sites/*.caddy
CADDY
  } >"$EDGE_DIR/Caddyfile"
}

# _write_site NAME: the customer's address, or a plain answer while suspended
_write_site() {
  local name="$1" file tls=""
  file="$EDGE_DIR/sites/$name.caddy"
  # "internal" signs with the proxy's own authority: for a test host without a public name.
  [ "$(cloud KUBEIQ_CLOUD_TLS acme)" = internal ] && tls=$'\ttls internal\n'
  # Only a customer that passed its checks has an address. One still being set up or restored
  # is reachable by nobody, whatever another command reloads the proxy for.
  case "$(tenant "$name" TENANT_STATUS)" in active | suspended | checking) ;; *) rm -f "$file"; return 0 ;; esac
  if [ "$(tenant "$name" TENANT_STATUS)" = checking ]; then
    # Starting again after an upgrade or a suspension: not reachable until its checks passed.
    printf '%s {\n%s\trespond "This KubeiQ workspace is being updated. It is back in a few minutes." 503\n}\n' \
      "$(tenant "$name" TENANT_HOST)" "$tls" >"$file"
  elif [ "$(tenant "$name" TENANT_STATUS)" = suspended ]; then
    printf '%s {\n%s\trespond "This KubeiQ workspace is suspended. Write to KubeiQ support to open it again." 503\n}\n' \
      "$(tenant "$name" TENANT_HOST)" "$tls" >"$file"
  else
    printf '%s {\n%s\timport kubeiq kq-%s\n}\n' "$(tenant "$name" TENANT_HOST)" "$tls" "$name" >"$file"
  fi
}

_edge_running() { [ "$(docker inspect -f '{{.State.Running}}' kq-edge 2>/dev/null)" = true ]; }

# Every customer's site and network on the proxy, then a reload without dropping connections.
_edge_sync() {
  local name
  _edge_running || fail "The edge proxy is not running. Run: $CLOUD_DIR/setup-host"
  rm -f "$EDGE_DIR"/sites/*.caddy
  for name in $(tenant_names); do
    _write_site "$name"
    if docker network inspect "kq-$name" >/dev/null 2>&1; then
      docker network connect "kq-$name" kq-edge >/dev/null 2>&1 || true # already joined
    fi
  done
  # The whole folder, so a customer that is gone leaves no site behind.
  docker exec kq-edge rm -rf /etc/caddy/sites
  docker cp -q "$EDGE_DIR/." kq-edge:/etc/caddy/ >/dev/null
  docker exec kq-edge caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 ||
    fail "The proxy refused its configuration: docker exec kq-edge caddy validate --config /etc/caddy/Caddyfile"
  docker exec kq-edge caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 ||
    fail "The proxy did not reload: docker logs kq-edge"
}

t_setup_host() {
  _write_caddyfile
  say "Starting the edge proxy"
  _edge up --detach --remove-orphans --force-recreate >/dev/null 2>&1 || _edge up --detach
  local tries=0
  until _edge_running && docker exec kq-edge caddy version >/dev/null 2>&1; do
    tries=$((tries + 1))
    [ "$tries" -ge 30 ] && fail "The edge proxy did not start: docker logs kq-edge"
    sleep 1
  done
  _edge_sync
}

# The next free /28 of the pool: room for the three containers, the proxy and the gateway.
t_allocate() {
  local prefix used i subnet
  prefix="$(cloud KUBEIQ_CLOUD_SUBNET_PREFIX 10.201)"
  used=" $(for n in $(tenant_names); do tenant "$n" TENANT_SUBNET; done | tr '\n' ' ')"
  i=0
  while [ "$i" -lt 4096 ]; do
    subnet="$prefix.$((i / 16)).$((i % 16 * 16))/28"
    case "$used" in *" $subnet "*) ;; *)
      set_var "$(tenant_env "$1")" TENANT_SUBNET "$subnet"
      return 0
      ;;
    esac
    i=$((i + 1))
  done
  fail "No free network left in $prefix.0.0/16"
}

t_images() {
  # Images that are already here (a test build, an air-gapped host) need no registry.
  _compose "$1" pull --quiet >/dev/null 2>&1 ||
    warn "Could not pull the images for $(tenant "$1" TENANT_VERSION); using the ones on this host"
}

t_up() {
  _compose "$1" up --detach --remove-orphans >/dev/null 2>&1 || _compose "$1" up --detach --remove-orphans
}

t_expose() { _edge_sync; }
t_hide() { _edge_sync; } # the address answers for the customer's state, not from its KubeiQ

# t_ready NAME: the API answers and reaches its database
t_ready() {
  [ "$(docker inspect -f '{{.State.Health.Status}}' "kq-$1-backend" 2>/dev/null)" = healthy ]
}

t_logs_hint() { printf 'docker logs kq-%s-backend' "$1"; }

# t_python NAME CODE [VAR=VALUE]: run a snippet inside the customer's API container
t_python() {
  local name="$1" code="$2"
  shift 2
  local args=()
  for pair in "$@"; do args+=(-e "$pair"); done
  docker exec ${args[@]+"${args[@]}"} "kq-$name-backend" python -I -c "$code" </dev/null
}

t_dump() {
  docker exec "kq-$1-postgres" pg_dump -U kubeiq -d kubeiq -Fc --no-owner >"$2"
}

# t_dump_ok FILE NAME: the dump can be read back
t_dump_ok() {
  docker exec -i "kq-$2-postgres" pg_restore --list <"$1" >/dev/null
}

_psql() { docker exec -i "kq-$1-postgres" psql -v ON_ERROR_STOP=1 -q -U kubeiq -d postgres "${@:2}"; }

# t_load_beside NAME FILE: read a dump into a database next to the live one. Nothing the
# customer has is touched; a dump that does not load ends here.
t_load_beside() {
  _psql "$1" -c "DROP DATABASE IF EXISTS kubeiq_restore WITH (FORCE)" -c "CREATE DATABASE kubeiq_restore OWNER kubeiq" </dev/null >/dev/null &&
    docker exec -i "kq-$1-postgres" pg_restore -U kubeiq -d kubeiq_restore --no-owner --exit-on-error <"$2" && return 0
  _psql "$1" -c "DROP DATABASE IF EXISTS kubeiq_restore WITH (FORCE)" </dev/null >/dev/null 2>&1 || true
  return 1
}

# t_switch NAME: with the API stopped, the loaded database takes the live one's place. When that
# does not work the API starts again on what it had, and 1 is returned: nothing changed.
t_switch() {
  _compose "$1" stop backend >/dev/null 2>&1 || true
  swap_databases "$1" && return 0
  t_up "$1" >/dev/null 2>&1 || warn "Could not start $1 again: $(t_logs_hint "$1")"
  return 1
}

# t_switch_start NAME: KubeiQ starts on the restored data, with the keys now in secrets.env
t_switch_start() { t_up "$1"; }

# t_switch_done NAME: KubeiQ is healthy on the restored data; what it replaced can go
t_switch_done() {
  _psql "$1" -c "DROP DATABASE IF EXISTS kubeiq_before_restore WITH (FORCE)" </dev/null >/dev/null 2>&1 || true
}

t_start_database() {
  _compose "$1" up --detach postgres >/dev/null 2>&1
  local tries=0
  until [ "$(docker inspect -f '{{.State.Health.Status}}' "kq-$1-postgres" 2>/dev/null)" = healthy ]; do
    tries=$((tries + 1))
    [ "$tries" -ge 60 ] && fail "The database of $1 did not start: docker logs kq-$1-postgres"
    sleep 1
  done
}

t_suspend() {
  _compose "$1" stop >/dev/null 2>&1
  _edge_sync
}

t_resume() { t_up "$1"; } # the caller opens the address once the checks passed

# t_destroy NAME: containers, network and volumes. The caller took the final backup.
t_destroy() {
  docker network disconnect "kq-$1" kq-edge >/dev/null 2>&1 || true
  _compose "$1" down --volumes --remove-orphans >/dev/null 2>&1 || _compose "$1" down --volumes --remove-orphans
  rm -f "$EDGE_DIR/sites/$1.caddy"
}

t_forget() { _edge_running && _edge_sync; }

# Asks the proxy for the customer's address, the way a browser arrives, from the customer's own
# container: no published port, no DNS and no tool on this machine is needed, so it also works
# when Docker runs elsewhere. Prints the HTTP status. KQ_VERIFY=1 checks the certificate too.
PROBE_PY='
import http.client, os, socket, ssl
host = os.environ["KQ_HOST"]
context = ssl.create_default_context()
if os.environ.get("KQ_VERIFY") != "1":
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
class ToEdge(http.client.HTTPSConnection):
    def connect(self):
        raw = socket.create_connection(("kq-edge", 443), 8)
        self.sock = context.wrap_socket(raw, server_hostname=host)
connection = ToEdge(host, 443, timeout=8, context=context)
connection.request("GET", "/healthz", headers={"Host": host})
print(connection.getresponse().status)
'

# t_health NAME: "ok", or one line that says what is wrong
t_health() {
  local name="$1" service state verify=1 code
  for service in postgres backend frontend; do
    state="$(docker inspect -f '{{.State.Status}}' "kq-$name-$service" 2>/dev/null || echo missing)"
    [ "$state" = running ] || { printf '%s is %s' "$service" "$state"; return 0; }
  done
  t_ready "$name" || { printf 'the API is not ready'; return 0; }
  [ "$(cloud KUBEIQ_CLOUD_TLS acme)" = internal ] && verify=0
  code="$(t_python "$name" "$PROBE_PY" "KQ_HOST=$(tenant "$name" TENANT_HOST)" "KQ_VERIFY=$verify" 2>&1 | tail -n 1)"
  case "$code" in
    200) printf ok ;;
    *CERTIFICATE_VERIFY_FAILED* | *certificate*) printf 'the address has no valid certificate yet' ;;
    [0-9][0-9][0-9]) printf 'the address answers %s' "$code" ;;
    *) printf 'the proxy does not answer for the address' ;;
  esac
}

# Tries addresses a customer's KubeiQ must never reach, from inside its own container, and
# reads the answers as a signature of our own rules (egress-firewall):
# - the canary 192.0.0.8:9, an address nothing can be at, is refused with a TCP reset. Only our
#   chain does that, so it proves the chain is in this container's path;
# - private and metadata addresses are rejected at once as "network unreachable";
# - this host itself as "host unreachable".
# Anything else is not proof. A connection, a refusal by a real machine or a timeout mean a
# packet may have left; "unreachable" without the canary can be another firewall or a missing
# route, which says nothing about the other addresses.
EGRESS_PY='
import errno, socket, sys
def gateway():
    with open("/proc/net/route") as table:
        for line in table.read().splitlines()[1:]:
            f = line.split()
            if f[1] == "00000000":
                return socket.inet_ntoa(bytes.fromhex(f[2])[::-1])
def attempt(address, port):
    s = socket.socket()
    s.settimeout(3)
    code = s.connect_ex((address, port))
    s.close()
    return code
def name(code):
    return "connected" if code == 0 else errno.errorcode.get(code, str(code))
canary = attempt("192.0.0.8", 9)
if canary != errno.ECONNREFUSED:
    print("the egress rules are not in the path of this container (the canary answered %s)" % name(canary))
    sys.exit()
targets = [("169.254.169.254", 80), ("10.255.255.254", 443), ("192.168.255.254", 443), ("172.31.255.254", 443), ("100.64.0.1", 443), ("168.63.129.16", 80)]
open_ = []
for address, port in targets:
    code = attempt(address, port)
    if code != errno.ENETUNREACH:
        open_.append("%s:%s %s" % (address, port, name(code)))
host = gateway()
if host:
    code = attempt(host, 22)
    if code != errno.EHOSTUNREACH:
        open_.append("this host %s:22 %s" % (host, name(code)))
print("closed" if not open_ else "not blocked: " + ", ".join(open_[:3]))
'

# The same question asked of iptables, where this command can ask it: as root, with Docker on
# this machine.
_rules_missing() {
  [ "$(id -u)" = 0 ] && [ -z "${DOCKER_HOST:-}" ] && command -v iptables >/dev/null 2>&1 || return 1
  case "$(cloud KUBEIQ_CLOUD_DOCKER_CONTEXT default)" in default | "") ;; *) return 1 ;; esac
  ! "$CLOUD_DIR/egress-firewall" status >/dev/null 2>&1
}

# t_egress NAME: "closed", or what was not blocked
t_egress() {
  local found
  if _rules_missing; then
    printf 'the egress rules are not in iptables on this host'
    return 0
  fi
  found="$(t_python "$1" "$EGRESS_PY" 2>/dev/null | tail -n 1)"
  printf '%s' "${found:-the check could not run in kq-$1-backend}"
}

t_egress_fix() { printf 'Run: sudo %s/egress-firewall install' "$CLOUD_DIR"; }

# t_usage NAME: memory in use, for list-tenants
t_usage() {
  docker stats --no-stream --format '{{.MemUsage}}' "kq-$1-backend" "kq-$1-frontend" "kq-$1-postgres" 2>/dev/null |
    awk '{ v = $1; n = v + 0; if (v ~ /GiB/) n *= 1024; else if (v ~ /KiB/) n /= 1024; s += n } END { if (NR) printf "%d MiB", s; else printf "-" }'
}
