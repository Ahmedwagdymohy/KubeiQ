#!/usr/bin/env bash
# The Compose target: one small VM, a set of containers per customer, one edge proxy (Caddy) that
# gets a certificate for every customer's address. Sourced by lib.sh; see target-kubernetes.sh
# for the same functions on a cluster.

EDGE_DIR="$CLOUD_HOME/edge"

t_requirements() {
  need docker "https://docs.docker.com/get-docker/"
  docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 is required (docker compose)"
  docker info >/dev/null 2>&1 || fail "Docker is not running"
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
  if [ "$(tenant "$name" TENANT_STATUS)" = suspended ]; then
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

# t_load NAME FILE: replace the whole database with a dump. The API must be stopped.
t_load() {
  local psql=(docker exec -i "kq-$1-postgres" psql -v ON_ERROR_STOP=1 -q -U kubeiq -d postgres)
  "${psql[@]}" -c "DROP DATABASE IF EXISTS kubeiq WITH (FORCE)" -c "CREATE DATABASE kubeiq OWNER kubeiq"
  docker exec -i "kq-$1-postgres" pg_restore -U kubeiq -d kubeiq --no-owner --exit-on-error <"$2"
}

t_stop_app() { _compose "$1" stop backend >/dev/null 2>&1; }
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

t_resume() {
  t_up "$1"
  _edge_sync
}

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

# t_usage NAME: memory in use, for list-tenants
t_usage() {
  docker stats --no-stream --format '{{.MemUsage}}' "kq-$1-backend" "kq-$1-frontend" "kq-$1-postgres" 2>/dev/null |
    awk '{ v = $1; n = v + 0; if (v ~ /GiB/) n *= 1024; else if (v ~ /KiB/) n /= 1024; s += n } END { if (NR) printf "%d MiB", s; else printf "-" }'
}
