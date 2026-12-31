#!/bin/sh
# Issue a KubeiQ license key in one line. For the vendor; run on the machine that has the
# signing key. See docs/selling.md.
#
#   ee/tools/issue-license.sh pro "Acme GmbH"            # 12 months
#   ee/tools/issue-license.sh pro "Acme GmbH" 1          # 1 month
#   ee/tools/issue-license.sh enterprise "Big Corp" 12 --clusters 200
#
# The signing key is never in this repository. Say where it is once, in your shell profile:
#   export KUBEIQ_LICENSE_PRIVATE_KEY=~/kubeiq-license-2027-a.pem
#   export KUBEIQ_LICENSE_LEDGER=~/kubeiq-licenses.jsonl      # optional: a list of what you issued
#
# The key is printed alone on standard output, so `| pbcopy` puts it on the clipboard.
set -eu

if [ "$#" -lt 2 ]; then
  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
fi

plan=$1
customer=$2
shift 2
months=12
case "${1:-}" in
  '' | -*) ;;
  *)
    months=$1
    shift
    ;;
esac

if [ -z "${KUBEIQ_LICENSE_PRIVATE_KEY:-}" ]; then
  echo "Set KUBEIQ_LICENSE_PRIVATE_KEY to the path of the signing key file (see docs/selling.md)." >&2
  exit 2
fi

cd "$(dirname "$0")/../../backend"
exec uv run --quiet python ../ee/tools/license_tool.py sign \
  --plan "$plan" --customer "$customer" --months "$months" "$@"
