#!/bin/sh
# Check the Helm chart: lint it, render it the ways people install it (kubeiq/ci/*-values.yaml), and
# test what came out (backend/tests/test_helm_chart.py). `make check-chart` runs this.
#
#   HELM=/path/to/helm        the helm to use                            (default: helm)
#   KUBECONFORM=/path/to/it   also validate against the Kubernetes and Gateway API schemas when it is
#                             installed                                  (default: kubeconform)
#   SERVER_DRY_RUN=<context>  also let the cluster of this kubectl context validate the objects. Nothing
#                             is created. The context is named, never the current one: that may be
#                             a production cluster
set -eu

here=$(cd "$(dirname "$0")" && pwd)
chart="$here/kubeiq"
HELM="${HELM:-helm}"
KUBECONFORM="${KUBECONFORM:-kubeconform}"
command -v "$HELM" >/dev/null 2>&1 || { echo "helm is required: https://helm.sh/docs/intro/install/" >&2; exit 1; }

out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT

for values in "$chart"/ci/*-values.yaml; do
  name=$(basename "$values" -values.yaml)
  "$HELM" lint --strict --quiet "$chart" -f "$values"
  "$HELM" template kubeiq "$chart" --namespace kubeiq-system -f "$values" >"$out/$name.yaml"
  if command -v "$KUBECONFORM" >/dev/null 2>&1; then
    "$KUBECONFORM" -strict -summary -schema-location default \
      -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
      "$out/$name.yaml"
  fi
  if [ -n "${SERVER_DRY_RUN:-}" ]; then
    [ "$SERVER_DRY_RUN" != 1 ] || { echo "SERVER_DRY_RUN takes the name of a kubectl context" >&2; exit 1; }
    # In "default", which exists on every cluster.
    "$HELM" template kubeiq "$chart" --namespace default -f "$values" |
      kubectl --context "$SERVER_DRY_RUN" apply --dry-run=server -n default -f - >/dev/null
  fi
  echo "ok  $name"
done
command -v "$KUBECONFORM" >/dev/null 2>&1 || echo "kubeconform is not installed: the schemas were not checked"

"$HELM" package "$chart" --destination "$out" >/dev/null
cd "$here/../../backend" && KUBEIQ_TEST_HELM="$HELM" uv run pytest -q tests/test_helm_chart.py
