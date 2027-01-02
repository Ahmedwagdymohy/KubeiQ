#!/usr/bin/env bash
# The Kubernetes target: a namespace per customer, installed with the Helm chart
# (deploy/helm/kubeiq), closed in by a NetworkPolicy, a quota and the "restricted" pod standard.
# Sourced by lib.sh; the same functions as target-compose.sh.
#
# The cluster is always named explicitly (KUBEIQ_CLOUD_KUBECONFIG, and KUBEIQ_CLOUD_CONTEXT when
# the file has several): these commands never use whatever kubectl points at by default.
# Everything goes to kubectl and helm on standard input, so KUBEIQ_CLOUD_KUBECTL and
# KUBEIQ_CLOUD_HELM can be wrappers that run them somewhere else.

RELEASE=kubeiq # so the chart names everything "kubeiq": statefulset/kubeiq, pod kubeiq-0

_k() {
  local tool
  tool="$(cloud KUBEIQ_CLOUD_KUBECTL kubectl)"
  if [ -n "$(cloud KUBEIQ_CLOUD_KUBECONFIG)" ]; then
    set -- --kubeconfig "$(cloud KUBEIQ_CLOUD_KUBECONFIG)" "$@"
  fi
  [ -z "$(cloud KUBEIQ_CLOUD_CONTEXT)" ] || set -- --context "$(cloud KUBEIQ_CLOUD_CONTEXT)" "$@"
  "$tool" "$@"
}

_helm() {
  local tool
  tool="$(cloud KUBEIQ_CLOUD_HELM helm)"
  if [ -n "$(cloud KUBEIQ_CLOUD_KUBECONFIG)" ]; then
    set -- --kubeconfig "$(cloud KUBEIQ_CLOUD_KUBECONFIG)" "$@"
  fi
  [ -z "$(cloud KUBEIQ_CLOUD_CONTEXT)" ] || set -- --kube-context "$(cloud KUBEIQ_CLOUD_CONTEXT)" "$@"
  "$tool" "$@"
}

_ns() { printf 'kq-%s' "$1"; }
_chart() { cloud KUBEIQ_CLOUD_CHART "$REPO_DIR/deploy/helm/kubeiq"; }

t_requirements() {
  need "$(cloud KUBEIQ_CLOUD_KUBECTL kubectl)"
  need "$(cloud KUBEIQ_CLOUD_HELM helm)" "https://helm.sh/docs/intro/install/"
  [ -n "$(cloud KUBEIQ_CLOUD_KUBECONFIG)" ] || [ -n "$(cloud KUBEIQ_CLOUD_KUBECTL)" ] ||
    fail "Name the hosting cluster: KUBEIQ_CLOUD_KUBECONFIG=<file> in $CLOUD_ENV. These commands never use kubectl's default cluster"
}

t_url() { printf 'https://%s' "$(tenant "$1" TENANT_HOST)"; }

t_setup_host() {
  say "Checking the hosting cluster"
  _k version -o json 2>/dev/null | grep -q serverVersion || fail "kubectl cannot reach the hosting cluster"
  [ -n "$(cloud KUBEIQ_CLOUD_HELM)" ] || [ -f "$(_chart)/Chart.yaml" ] ||
    fail "The Helm chart is not at $(_chart). Set KUBEIQ_CLOUD_CHART to where it is"
  [ -n "$(cloud KUBEIQ_CLOUD_INGRESS_NAMESPACE)" ] ||
    warn "KUBEIQ_CLOUD_INGRESS_NAMESPACE is not set: any pod of this cluster may open a customer's KubeiQ. Set it to the ingress controller's namespace"
  [ -n "$(cloud KUBEIQ_CLOUD_CLUSTER_ISSUER)" ] ||
    warn "KUBEIQ_CLOUD_CLUSTER_ISSUER is not set: no certificates are requested. Set it to a cert-manager ClusterIssuer"
  note "A NetworkPolicy only works when the cluster's network enforces it (Calico, Cilium, GKE Dataplane V2, ...)."
}

t_remember_host() { :; }
t_allocate() { :; }
t_images() { :; }
t_expose() { t_up "$1"; }
t_hide() { :; } # the next t_up takes the ingress away
t_forget() { :; }

# The namespace with its guard rails. Applied at every start, so a changed limit takes effect.
_isolation() {
  local name="$1" ns
  ns="$(_ns "$name")"
  sed -e "s/__NS__/$ns/g" -e "s/__TENANT__/$name/g" \
    -e "s/__MEMORY__/$(cloud KUBEIQ_CLOUD_QUOTA_MEMORY 6Gi)/g" \
    -e "s/__CPU__/$(cloud KUBEIQ_CLOUD_QUOTA_CPU 6)/g" \
    -e "s/__DISK__/$(tenant "$name" TENANT_DISK)/g" \
    "$CLOUD_DIR/kubernetes/isolation.yaml" | _k apply -f - >/dev/null
}

# The keys, as Secrets the chart is pointed at. Built here and piped in: never on a command line.
_secrets() {
  local name="$1" secrets license
  secrets="$(tenant_secrets "$name")"
  license="$(get_var "$secrets" KUBEIQ_LICENSE_KEY)"
  {
    cat <<YAML
apiVersion: v1
kind: Secret
metadata: {name: kubeiq-keys, namespace: $(_ns "$name")}
type: Opaque
stringData:
  KUBEIQ_SECRET_KEY: "$(get_var "$secrets" KUBEIQ_SECRET_KEY)"
  KUBEIQ_MASTER_KEY: "$(get_var "$secrets" KUBEIQ_MASTER_KEY)"
---
apiVersion: v1
kind: Secret
metadata: {name: kubeiq-env, namespace: $(_ns "$name")}
type: Opaque
stringData:
  KUBEIQ_CLOUD_TENANT: "$name"
YAML
    [ -z "$license" ] || printf '  KUBEIQ_LICENSE_KEY: "%s"\n' "$license"
  } | _k apply -f - >/dev/null
}

_values() {
  local name="$1" issuer class ingress_ns storage
  issuer="$(cloud KUBEIQ_CLOUD_CLUSTER_ISSUER)"
  class="$(cloud KUBEIQ_CLOUD_INGRESS_CLASS)"
  ingress_ns="$(cloud KUBEIQ_CLOUD_INGRESS_NAMESPACE)"
  storage="$(cloud KUBEIQ_CLOUD_STORAGE_CLASS)"
  cat <<YAML
# Written by deploy/cloud for $name. Edit tenant.env or cloud.env, not this.
url: $(t_url "$name")
images:
  backend: $(cloud KUBEIQ_BACKEND_IMAGE ghcr.io/ahmedwagdymohy/kubeiq-backend)
  frontend: $(cloud KUBEIQ_FRONTEND_IMAGE ghcr.io/ahmedwagdymohy/kubeiq-frontend)
  tag: "$(tenant "$name" TENANT_VERSION)"
keys:
  encryption: {existingSecret: kubeiq-keys}
  master: {existingSecret: kubeiq-keys}
# The license key of a paid plan arrives from this Secret.
envFromSecret: kubeiq-env
env:
  # Public addresses only, no cloud identity of this cluster's nodes (core/hosted.py).
  KUBEIQ_HOSTED: "true"
  # Hosted mode refuses private log stores, MCP servers and metrics addresses by itself. Said
  # here too, so the customer's environment shows it and a build without that rule obeys it.
  KUBEIQ_ALLOW_PRIVATE_SOURCES: "false"
  KUBEIQ_LOG_JSON: "true"
# The cluster this runs in is ours. The customer never sees it: no role, no token.
cluster:
  enabled: false
persistence:
  size: $(tenant "$name" TENANT_DISK)
  storageClass: "$storage"
# No address until the customer passed its checks (hosted mode, closed network).
ingress:
  enabled: $([ "$(tenant "$name" TENANT_STATUS)" = active ] && printf true || printf false)
  className: "$class"
  host: $(tenant "$name" TENANT_HOST)
  tlsSecret: kubeiq-tls
  annotations: {$([ -z "$issuer" ] || printf 'cert-manager.io/cluster-issuer: %s' "$issuer")}
networkPolicy:
  enabled: true
  from: [$([ -z "$ingress_ns" ] || printf '{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: %s}}}' "$ingress_ns")]
resources:
  backend:
    requests: {cpu: 200m, memory: 512Mi}
    limits: {cpu: "$(tenant "$name" TENANT_BACKEND_CPUS)", memory: $(_quantity "$(tenant "$name" TENANT_BACKEND_MEMORY)")}
  frontend:
    requests: {cpu: 50m, memory: 128Mi}
    limits: {cpu: "$(tenant "$name" TENANT_FRONTEND_CPUS)", memory: $(_quantity "$(tenant "$name" TENANT_FRONTEND_MEMORY)")}
  postgres:
    requests: {cpu: 50m, memory: 128Mi}
    limits: {cpu: "$(tenant "$name" TENANT_POSTGRES_CPUS)", memory: $(_quantity "$(tenant "$name" TENANT_POSTGRES_MEMORY)")}
YAML
}

# Docker writes 2g and 512m; Kubernetes wants 2Gi and 512Mi.
_quantity() { printf '%s' "$1" | sed -E 's/^([0-9]+)g$/\1Gi/; s/^([0-9]+)m$/\1Mi/'; }

t_up() {
  local name="$1"
  _isolation "$name"
  _secrets "$name"
  _values "$name" | _helm upgrade --install "$RELEASE" "$(_chart)" --namespace "$(_ns "$name")" --values - >/dev/null
  # After a suspend the chart's one replica is back; nothing else to do.
}

t_ready() {
  [ "$(_k -n "$(_ns "$1")" get pod "$RELEASE-0" -o 'jsonpath={.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)" = True ]
}

t_logs_hint() { printf 'kubectl -n %s logs %s-0 -c backend' "$(_ns "$1")" "$RELEASE"; }

t_python() {
  local name="$1" code="$2"
  shift 2
  _k -n "$(_ns "$name")" exec "$RELEASE-0" -c backend -- env "$@" python -I -c "$code" </dev/null
}

_pg() { _k -n "$(_ns "$1")" exec -i "$RELEASE-0" -c postgres -- "${@:2}"; }

t_dump() { _pg "$1" pg_dump -U kubeiq -d kubeiq -Fc --no-owner </dev/null >"$2"; }
t_dump_ok() { _pg "$2" pg_restore --list <"$1" >/dev/null; }

_psql() { _pg "$1" psql -v ON_ERROR_STOP=1 -q -U kubeiq -d postgres "${@:2}"; }

# t_load_beside NAME FILE: read a dump into a database next to the live one. Nothing the
# customer has is touched; a dump that does not load ends here.
t_load_beside() {
  _psql "$1" -c "DROP DATABASE IF EXISTS kubeiq_restore WITH (FORCE)" -c "CREATE DATABASE kubeiq_restore OWNER kubeiq" </dev/null >/dev/null &&
    _pg "$1" pg_restore -U kubeiq -d kubeiq_restore --no-owner --exit-on-error <"$2" && return 0
  _psql "$1" -c "DROP DATABASE IF EXISTS kubeiq_restore WITH (FORCE)" </dev/null >/dev/null 2>&1 || true
  return 1
}

# t_switch NAME: the database and the API share one pod, so the API cannot be stopped alone.
# The restored database takes the live one's place closed to every connection: the API still
# running with the old keys never reads it.
t_switch() { swap_databases "$1" closed; }

# t_switch_start NAME: a new pod with the keys from the backup, and only then the database opens
t_switch_start() {
  local name="$1" tries=0
  t_suspend "$name" || return 1
  t_up "$name" || return 1
  _k -n "$(_ns "$name")" scale "statefulset/$RELEASE" --replicas=1 >/dev/null || return 1
  until open_database "$name" 2>/dev/null; do
    tries=$((tries + 1))
    [ "$tries" -ge 90 ] && return 1
    sleep 2
  done
  _k -n "$(_ns "$name")" rollout status "statefulset/$RELEASE" --timeout=300s >/dev/null
}

t_switch_done() {
  _psql "$1" -c "DROP DATABASE IF EXISTS kubeiq_before_restore WITH (FORCE)" </dev/null >/dev/null 2>&1 || true
}

# The database runs in the pod, so the pod must run. A customer that does not exist yet (a
# restore onto a fresh cluster) is installed first.
t_start_database() {
  local name="$1" tries=0
  if _k -n "$(_ns "$name")" get "statefulset/$RELEASE" >/dev/null 2>&1; then
    _k -n "$(_ns "$name")" scale "statefulset/$RELEASE" --replicas=1 >/dev/null
  else
    t_up "$name"
  fi
  until t_ready "$name"; do
    tries=$((tries + 1))
    [ "$tries" -ge 150 ] && fail "The pod of $name did not start: $(t_logs_hint "$name")"
    sleep 2
  done
}

t_suspend() {
  _k -n "$(_ns "$1")" scale "statefulset/$RELEASE" --replicas=0 >/dev/null
  _k -n "$(_ns "$1")" wait --for=delete "pod/$RELEASE-0" --timeout=120s >/dev/null 2>&1 || true
}

# The release is applied again first: while the customer is not "active" it has no ingress.
t_resume() {
  t_up "$1"
  _k -n "$(_ns "$1")" scale "statefulset/$RELEASE" --replicas=1 >/dev/null
}

# The release, then the namespace with the volume and the keys in it. The caller took the backup.
t_destroy() {
  _helm uninstall "$RELEASE" --namespace "$(_ns "$1")" --wait >/dev/null 2>&1 || true
  _k delete namespace "$(_ns "$1")" --wait=true --timeout=180s >/dev/null
}

# In the pod, through its own proxy, as the ingress reaches it. The ingress and its certificate
# are outside the pod: watch the public address with an outside monitor (see the operator runbook).
HEALTH_PY='
import urllib.request
print(urllib.request.urlopen("http://127.0.0.1:8080/healthz", timeout=8).status)
'

t_health() {
  local name="$1" phase code
  phase="$(_k -n "$(_ns "$name")" get pod "$RELEASE-0" -o 'jsonpath={.status.phase}' 2>/dev/null || true)"
  [ "$phase" = Running ] || { printf 'the pod is %s' "${phase:-missing}"; return 0; }
  t_ready "$name" || { printf 'the pod is not ready'; return 0; }
  code="$(t_python "$name" "$HEALTH_PY" 2>/dev/null | tail -n 1)"
  [ "$code" = 200 ] || { printf 'KubeiQ answers %s inside the pod' "${code:-nothing}"; return 0; }
  printf ok
}

# From inside the customer's pod: places it must not reach, and that are known to answer, so
# that silence means "blocked" and not "nothing there".
# - its own node's kubelet (KQ_NODE, port 10250), which listens on every node;
# - the Kubernetes API behind its service, when the API's real addresses (KQ_API) are private.
#   Where the control plane has a public address the policy allows it like any public address,
#   so a connection there proves nothing and it is not tried;
# - the cloud's metadata service, which only counts when it connects.
# Without one private place that is known to answer, the check cannot decide and says so.
EGRESS_PY='
import ipaddress, os, socket
def attempt(address, port):
    s = socket.socket()
    s.settimeout(4)
    try:
        return s.connect_ex((address, port)) == 0
    except OSError:
        return False
    finally:
        s.close()
def private(text):
    try:
        return not ipaddress.ip_address(text).is_global
    except ValueError:
        return False
known = []
node = os.environ.get("KQ_NODE", "")
if private(node):
    known.append((node, int(os.environ.get("KQ_NODE_PORT", "10250")), "its node"))
api = os.environ.get("KQ_API", "").split()
service = os.environ.get("KUBERNETES_SERVICE_HOST")
if service and api and all(private(a) for a in api):
    known.append((service, int(os.environ.get("KUBERNETES_SERVICE_PORT", "443")), "the Kubernetes API"))
reached = ["%s (%s:%s)" % (what, a, p) for a, p, what in known if attempt(a, p)]
if attempt("169.254.169.254", 80):
    reached.append("the metadata service (169.254.169.254:80)")
if reached:
    print("not blocked: " + ", ".join(reached))
elif not known:
    print("the check cannot decide: neither the node nor the Kubernetes API has a private address to try")
else:
    print("closed")
'

t_egress() {
  local name="$1" found node api
  node="$(_k -n "$(_ns "$name")" get pod "$RELEASE-0" -o 'jsonpath={.status.hostIP}' 2>/dev/null || true)"
  api="$(_k -n default get endpoints kubernetes -o 'jsonpath={.subsets[*].addresses[*].ip}' 2>/dev/null || true)"
  found="$(t_python "$name" "$EGRESS_PY" "KQ_NODE=$node" "KQ_API=$api" 2>/dev/null | tail -n 1)"
  printf '%s' "${found:-the check could not run in the pod}"
}

t_egress_fix() {
  printf 'The NetworkPolicy "public-internet-only" is not enforced: this cluster needs a network that enforces policies (Calico, Cilium, GKE Dataplane V2)'
}

t_usage() {
  _k -n "$(_ns "$1")" top pod "$RELEASE-0" --no-headers 2>/dev/null | awk '{ print $3 } END { if (!NR) print "-" }' | sed 's/Mi$/ MiB/'
}
