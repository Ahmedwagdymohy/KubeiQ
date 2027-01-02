#!/bin/sh
# Install the chart on a throwaway local cluster (kind, k3d, minikube), wait until KubeiQ answers,
# check it, upgrade it and remove it. It creates the namespace kubeiq-try and a cluster-wide read
# role, and leaves the volume claim behind, as an uninstall does.
#
#   deploy/helm/try.sh --kubeconfig <file> --context <name>
#
# Both are required and never taken from the environment: the current kubectl context may be a
# cluster that matters. A cluster whose API server is not on this machine is refused.
#
#   HELM=/path/to/helm     the helm to use                          (default: helm)
#   KUBEIQ_TRY_PORT=3190   the local port for the checks            (default: 3190)
#   KUBEIQ_TRY_KEEP=1      leave the release installed at the end
#   KUBEIQ_TRY_TAG=0.6.0   the image tag to install                 (default: the chart's version)
#
# Prints how long the install took. Exits non-zero when any check fails.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
HELM="${HELM:-helm}"
port="${KUBEIQ_TRY_PORT:-3190}"
ns=kubeiq-try

kubeconfig="" context=""
while [ $# -gt 0 ]; do
  case "$1" in
    --kubeconfig) kubeconfig="${2:-}"; shift 2 ;;
    --context) context="${2:-}"; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
if [ -z "$kubeconfig" ] || [ -z "$context" ]; then
  echo "Usage: deploy/helm/try.sh --kubeconfig <file> --context <name>" >&2
  echo "Name the throwaway cluster: this never uses the current kubectl context." >&2
  exit 2
fi
[ -f "$kubeconfig" ] || { echo "No kubeconfig at $kubeconfig" >&2; exit 2; }
# Nothing below may fall back to another file or context.
unset KUBECONFIG HELM_KUBECONTEXT HELM_KUBEAPISERVER HELM_NAMESPACE || true

server=$(command kubectl --kubeconfig "$kubeconfig" config view --raw=false --flatten \
  -o "jsonpath={.clusters[?(@.name==\"$(command kubectl --kubeconfig "$kubeconfig" config view \
  -o "jsonpath={.contexts[?(@.name==\"$context\")].context.cluster}")\")].cluster.server}")
[ -n "$server" ] || { echo "The kubeconfig has no context named $context" >&2; exit 2; }
host=$(printf '%s' "$server" | sed -E 's#^[a-z]+://##; s#/.*$##; s#^\[(.*)\](:[0-9]+)?$#\1#; s#:[0-9]+$##')
case "$host" in
  127.0.0.1 | localhost | ::1 | 0.0.0.0 | host.docker.internal | kubernetes.docker.internal) ;;
  *) echo "Refusing to install on $host: this is for a throwaway cluster on this machine (kind)" >&2; exit 2 ;;
esac

kubectl() { command kubectl --kubeconfig "$kubeconfig" --context "$context" "$@"; }
helm() { command "$HELM" --kubeconfig "$kubeconfig" --kube-context "$context" "$@"; }
tag=""
[ -z "${KUBEIQ_TRY_TAG:-}" ] || tag="--set images.tag=$KUBEIQ_TRY_TAG"

fail() { echo "FAILED: $*" >&2; kubectl -n "$ns" get pods -o wide >&2 || true; exit 1; }

started=$(date +%s)
# shellcheck disable=SC2086 # $tag is one option or nothing
helm install kubeiq "$here/kubeiq" --namespace "$ns" --create-namespace $tag >/dev/null
kubectl -n "$ns" rollout status statefulset/kubeiq --timeout=600s >/dev/null || fail "the pod did not become ready"
echo "ok  installed and ready in $(($(date +%s) - started))s"

# The restricted Pod Security Standard: the server says what would be refused. Nothing is changed.
warnings=$(kubectl label --dry-run=server --overwrite namespace "$ns" \
  pod-security.kubernetes.io/enforce=restricted 2>&1 | grep -i "warning" || true)
[ -z "$warnings" ] || fail "not restricted: $warnings"
echo "ok  passes the restricted Pod Security Standard"

kubectl -n "$ns" port-forward service/kubeiq "$port:80" >/dev/null 2>&1 &
forward=$!
trap 'kill $forward 2>/dev/null || true' EXIT
code() { curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://127.0.0.1:$port$1" || true; }
tries=0
until [ "$(code /healthz)" = 200 ]; do
  tries=$((tries + 1)); [ "$tries" -lt 30 ] || fail "nothing answers on the Service"
  sleep 2
done
[ "$(code /login)" = 200 ] || fail "the app does not serve /login"
[ "$(code /api/v1/clusters)" = 401 ] || fail "the API answers without sign-in"
echo "ok  app and API answer on one address, the API asks for sign-in"

# The key never leaves the pod: only its checksum is compared.
sum() { kubectl -n "$ns" exec kubeiq-0 -c backend -- sha256sum /data/.kubeiq-master-key | cut -c1-16; }
before=$(sum)
# shellcheck disable=SC2086
helm upgrade kubeiq "$here/kubeiq" --namespace "$ns" --set podAnnotations.tried=again $tag >/dev/null
sleep 5
kubectl -n "$ns" rollout status statefulset/kubeiq --timeout=600s >/dev/null || fail "the upgrade did not become ready"
[ "$before" = "$(sum)" ] || fail "an upgrade replaced the master key"
echo "ok  an upgrade keeps the keys"

if [ "${KUBEIQ_TRY_KEEP:-0}" != 1 ]; then
  helm uninstall kubeiq --namespace "$ns" >/dev/null
  kubectl -n "$ns" get pvc data-kubeiq-0 >/dev/null 2>&1 || fail "the uninstall removed the volume claim"
  echo "ok  uninstalled; the volume claim is kept"
fi
