#!/usr/bin/env bash
# Record that KubeiQ ran on an environment: what the cluster is, and whether KubeiQ could read it,
# scan a namespace and report on upgrades there. Writes one JSON record; the verified environments
# page is built from those records and from nothing else (deploy/verify/build.py).
#
#   deploy/verify/record.sh --kubeconfig <file> --context <name> --cluster <id in KubeiQ> \
#       --url <KubeiQ address> --name "<how to call this environment>" [--namespace <one to scan>]
#       [--note "<one line>"] [--out docs/verified]
#
# The token comes from KUBEIQ_TOKEN (an API token or, on a test install, the master key). It is
# never written to the record. The kubeconfig and context must be named: this script never falls
# back to the current context, so it cannot describe one cluster while KubeiQ scans another.
#
# On the cluster it only reads (`kubectl get`). In KubeiQ it reads, and with --namespace it also
# starts one investigation of that namespace, which reads the cluster and stays in KubeiQ.
set -euo pipefail

kubeconfig="" context="" cluster="" url="" name="" namespace="" note="" out="docs/verified"
while [ $# -gt 0 ]; do
  case "$1" in
    --kubeconfig) kubeconfig="$2"; shift 2 ;;
    --context) context="$2"; shift 2 ;;
    --cluster) cluster="$2"; shift 2 ;;
    --url) url="${2%/}"; shift 2 ;;
    --name) name="$2"; shift 2 ;;
    --namespace) namespace="$2"; shift 2 ;;
    --note) note="$2"; shift 2 ;;
    --out) out="$2"; shift 2 ;;
    -h | --help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
for required in kubeconfig context cluster url name; do
  if [ -z "${!required}" ]; then echo "Missing --$required. See --help" >&2; exit 2; fi
done
: "${KUBEIQ_TOKEN:?Set KUBEIQ_TOKEN to an API token of this KubeiQ}"
for tool in kubectl curl python3; do
  command -v "$tool" >/dev/null || { echo "$tool is needed" >&2; exit 2; }
done

k() { kubectl --kubeconfig "$kubeconfig" --context "$context" --request-timeout=30s "$@"; }
api() { curl -fsS -m "${2:-60}" -H "Authorization: Bearer $KUBEIQ_TOKEN" "$url$1"; }
has() { k get "$1" -A -o name 2>/dev/null | grep -q "$2"; }

echo "Reading the cluster..." >&2
version="$(k version -o json | python3 -c 'import json,sys; print(json.load(sys.stdin)["serverVersion"]["gitVersion"])')"
nodes="$(k get nodes -o json)"
provider="$(printf '%s' "$nodes" | python3 -c '
import json, sys
nodes = json.load(sys.stdin)["items"]
first = nodes[0] if nodes else {}
pid = first.get("spec", {}).get("providerID", "")
labels = first.get("metadata", {}).get("labels", {})
kubelet = first.get("status", {}).get("nodeInfo", {}).get("kubeletVersion", "")
if pid.startswith("gce://"): print("GKE" if any(k.startswith("cloud.google.com/gke") for k in labels) else "Google Compute Engine")
elif pid.startswith("aws://"): print("EKS" if "eks.amazonaws.com/nodegroup" in labels or "-eks-" in kubelet else "AWS")
elif pid.startswith("azure://"): print("AKS" if "kubernetes.azure.com/cluster" in labels else "Azure")
elif pid.startswith("kind://"): print("kind")
elif pid.startswith("k3s://") or "+k3s" in kubelet: print("k3s")
elif "minikube.k8s.io/name" in labels: print("minikube")
elif "+rke2" in kubelet: print("RKE2")
elif "node.openshift.io/os_id" in labels: print("OpenShift")
else: print("Kubernetes")
')"
node_count="$(printf '%s' "$nodes" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["items"]))')"

found=()
has daemonsets "/calico-node$" && found+=("Calico")
has daemonsets "/cilium$" && found+=("Cilium")
has daemonsets "/aws-node$" && found+=("Amazon VPC CNI")
has daemonsets "/kindnet$" && found+=("kindnet")
has daemonsets "flannel" && found+=("Flannel")
has deployments "/istiod" && found+=("Istio")
has deployments "/linkerd-destination$" && found+=("Linkerd")
has deployments "/gatekeeper-controller-manager$" && found+=("Gatekeeper")
has deployments "/kyverno" && found+=("Kyverno")
has daemonsets "/falco$" && found+=("Falco")
has deployments "/kubeiq-agent$" && found+=("KubeiQ Agent")
addons="$(IFS=,; echo "${found[*]:-}")"

echo "Asking KubeiQ..." >&2
checks=()
check() { checks+=("$1=$2"); echo "  $1: $2" >&2; }

kubeiq_version="$( (api /healthz 20 || api /openapi.json 20) 2>/dev/null | python3 -c '
import json, sys
body = json.load(sys.stdin)
print(body.get("version") or body["info"]["version"])' 2>/dev/null || echo unknown)"
cluster_json="$(api /api/v1/clusters 60 || echo '[]')"
connection="$(printf '%s' "$cluster_json" | CLUSTER="$cluster" python3 -c '
import json, os, sys
for c in json.load(sys.stdin):
    if c["id"] == os.environ["CLUSTER"]:
        s = c.get("status") or {}
        print("%s|%s|%s" % (c.get("method", "?"), "ok" if s.get("reachable") and s.get("can_read") is not False else "failed", s.get("version") or ""))
        break
else:
    print("?|missing|")
')"
method="${connection%%|*}" rest="${connection#*|}"
seen_version="${rest#*|}"
check "connected" "${rest%%|*}"
# The cluster KubeiQ reads must be the one this script described.
if [ -n "$seen_version" ] && [ "$seen_version" != "$version" ]; then
  echo "KubeiQ sees Kubernetes $seen_version there, kubectl sees $version: not the same cluster" >&2
  exit 1
fi

encoded="$(CLUSTER="$cluster" python3 -c 'import os,urllib.parse; print(urllib.parse.quote(os.environ["CLUSTER"], safe=""))')"
if api "/api/v1/upgrades?cluster_id=$encoded" 120 >/dev/null 2>&1; then check "upgrade_advisor" ok; else check "upgrade_advisor" failed; fi

if [ -n "$namespace" ]; then
  body="$(CLUSTER="$cluster" NS="$namespace" python3 -c 'import json,os; print(json.dumps({"cluster_id": os.environ["CLUSTER"], "namespace": os.environ["NS"]}))')"
  started="$(curl -fsS -m 60 -H "Authorization: Bearer $KUBEIQ_TOKEN" -H 'Content-Type: application/json' -d "$body" "$url/api/v1/investigations" || echo '{}')"
  id="$(printf '%s' "$started" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("id",""))')"
  state="failed"
  if [ -n "$id" ]; then
    for _ in $(seq 1 90); do
      state="$(api "/api/v1/investigations/$id" 30 | python3 -c 'import json,sys; print(json.load(sys.stdin).get("status",""))' || echo "")"
      case "$state" in completed | failed) break ;; esac
      sleep 2
    done
  fi
  if [ "$state" = completed ]; then check "investigation" ok; else check "investigation" failed; fi
fi

mkdir -p "$out"
today="$(date -u +%Y-%m-%d)"
slug="$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9' '-' | sed 's/--*/-/g; s/^-//; s/-$//')"
file="$out/$today-$slug.json"
NAME="$name" PROVIDER="$provider" VERSION="$version" NODES="$node_count" ADDONS="$addons" \
  KUBEIQ="$kubeiq_version" METHOD="$method" NOTE="$note" TODAY="$today" CHECKS="${checks[*]}" python3 - >"$file" <<'PY'
import json, os
checks = dict(item.split("=", 1) for item in os.environ["CHECKS"].split())
print(json.dumps({
    "name": os.environ["NAME"],
    "date": os.environ["TODAY"],
    "kubeiq": os.environ["KUBEIQ"],
    "provider": os.environ["PROVIDER"],
    "kubernetes": os.environ["VERSION"],
    "nodes": int(os.environ["NODES"]),
    "connection": os.environ["METHOD"],
    "found": [a for a in os.environ["ADDONS"].split(",") if a],
    "checks": checks,
    "passed": all(v == "ok" for v in checks.values()),
    "note": os.environ["NOTE"],
}, indent=2))
PY
echo "Wrote $file" >&2
echo "Now run: python3 deploy/verify/build.py" >&2
