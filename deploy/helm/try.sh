#!/bin/sh
# Install the chart on the cluster of the current kubectl context, wait until KubeiQ answers, check
# it, upgrade it and remove it. For a throwaway cluster (kind): it creates the namespace
# kubeiq-try and leaves the volume claim behind, as an uninstall does.
#
#   HELM=/path/to/helm     the helm to use                          (default: helm)
#   KUBEIQ_TRY_PORT=3190   the local port for the checks            (default: 3190)
#   KUBEIQ_TRY_KEEP=1      leave the release installed at the end
#
# Prints how long the install took. Exits non-zero when any check fails.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
HELM="${HELM:-helm}"
port="${KUBEIQ_TRY_PORT:-3190}"
ns=kubeiq-try

fail() { echo "FAILED: $*" >&2; kubectl -n "$ns" get pods -o wide >&2 || true; exit 1; }

started=$(date +%s)
"$HELM" install kubeiq "$here/kubeiq" --namespace "$ns" --create-namespace >/dev/null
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
"$HELM" upgrade kubeiq "$here/kubeiq" --namespace "$ns" --set podAnnotations.tried=again >/dev/null
sleep 5
kubectl -n "$ns" rollout status statefulset/kubeiq --timeout=600s >/dev/null || fail "the upgrade did not become ready"
[ "$before" = "$(sum)" ] || fail "an upgrade replaced the master key"
echo "ok  an upgrade keeps the keys"

if [ "${KUBEIQ_TRY_KEEP:-0}" != 1 ]; then
  "$HELM" uninstall kubeiq --namespace "$ns" >/dev/null
  kubectl -n "$ns" get pvc data-kubeiq-0 >/dev/null 2>&1 || fail "the uninstall removed the volume claim"
  echo "ok  uninstalled; the volume claim is kept"
fi
