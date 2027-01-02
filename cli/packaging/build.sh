#!/usr/bin/env bash
# Build the kubeiq CLI for every platform, each as an archive that also holds the kubectl plugin
# name, and write checksums.txt plus the Homebrew formula and the krew manifest filled in for
# this version.
#
#   cli/packaging/build.sh <version> <output-dir>
#
# The builds are reproducible: no timestamps, no local paths.
set -euo pipefail

version="${1:?usage: build.sh <version> <output-dir>}"
out="${2:?usage: build.sh <version> <output-dir>}"
here="$(cd "$(dirname "$0")" && pwd)"
repo="https://github.com/Ahmedwagdymohy/KubeiQ"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

for target in linux/amd64 linux/arm64 darwin/amd64 darwin/arm64 windows/amd64 windows/arm64; do
  os="${target%/*}" arch="${target#*/}"
  name="kubeiq_${version}_${os}_${arch}"
  ext=""; [ "$os" = windows ] && ext=".exe"
  mkdir -p "$work/$name"
  (cd "$here/.." && CGO_ENABLED=0 GOOS="$os" GOARCH="$arch" go build -trimpath -buildvcs=false \
    -ldflags "-s -w -X main.version=$version" -o "$work/$name/kubeiq$ext" .)
  # kubectl finds plugins by this name: `kubectl kubeiq diagnose`.
  cp "$work/$name/kubeiq$ext" "$work/$name/kubectl-kubeiq$ext"
  cp "$here/../../LICENSE" "$work/$name/LICENSE"
  if [ "$os" = windows ]; then
    (cd "$work/$name" && zip -q -X "$out/$name.zip" "kubeiq$ext" "kubectl-kubeiq$ext" LICENSE)
  else
    tar -C "$work/$name" --owner=0 --group=0 --numeric-owner --mtime='2020-01-01 00:00:00' \
      -czf "$out/$name.tar.gz" "kubeiq" "kubectl-kubeiq" LICENSE 2>/dev/null ||
      tar -C "$work/$name" -czf "$out/$name.tar.gz" "kubeiq" "kubectl-kubeiq" LICENSE
  fi
done

(cd "$out" && shasum -a 256 kubeiq_"${version}"_* >checksums.txt)

sum() { awk -v f="kubeiq_${version}_$1" '$2 == f {print $1}' "$out/checksums.txt"; }
fill() {
  sed -e "s|{{VERSION}}|$version|g" -e "s|{{REPO}}|$repo|g" \
    -e "s|{{SHA_LINUX_AMD64}}|$(sum linux_amd64.tar.gz)|g" -e "s|{{SHA_LINUX_ARM64}}|$(sum linux_arm64.tar.gz)|g" \
    -e "s|{{SHA_DARWIN_AMD64}}|$(sum darwin_amd64.tar.gz)|g" -e "s|{{SHA_DARWIN_ARM64}}|$(sum darwin_arm64.tar.gz)|g" \
    -e "s|{{SHA_WINDOWS_AMD64}}|$(sum windows_amd64.zip)|g" -e "s|{{SHA_WINDOWS_ARM64}}|$(sum windows_arm64.zip)|g" "$1"
}
fill "$here/kubeiq.rb.tmpl" >"$out/kubeiq.rb"
fill "$here/kubeiq.krew.yaml.tmpl" >"$out/kubeiq.krew.yaml"
echo "Built $(ls "$out" | wc -l | tr -d ' ') files in $out"
