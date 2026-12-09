#!/usr/bin/env bash
# Run Core's toolchain audit the way self-toolchain-audit.yml does, on a tree.
#
# Evidence script for docs/campaigns/ci-fr01/SEMGREP-MCP.md; never run by a
# workflow. Same commands, in the same order, as the workflow's "Resolve" and
# "Audit the pinned toolchain (pip-audit)" steps: resolve with Core's pinned
# uv, validate the exceptions file (expired/malformed fail here), audit each
# layer with pip-audit into JSON (no ignore), then judge.
#
#   run_audit.sh TREE OUTDIR [TODAY]
#
# uv and pip-audit must be the versions toolchain-lock.json pins and on PATH.
set -euo pipefail
tree="$1"
out="$2"
today="${3:-$(date -u +%F)}"
mkdir -p "${out}"
cd "${tree}"
python3 -I tools/audit_core_toolchain.py resolve --uv uv --output-dir "${out}"
excepted="$(python3 -I tools/audit_core_toolchain.py exceptions --today "${today}")"
echo "toolchain audit: $(printf '%s' "${excepted}" | grep -c . || true) excepted advisory id(s)"
for layer in "${out}"/layer-*.txt; do
  echo "pip-audit: auditing $(grep -c '==' "${layer}") pinned package(s) from ${layer##*/}"
  rc=0
  pip-audit --desc on --disable-pip --no-deps -r "${layer}" \
    --format json --output "${layer%.txt}.json" || rc=$?
  if [ "${rc}" -gt 1 ] || [ ! -s "${layer%.txt}.json" ]; then
    echo "pip-audit could not audit ${layer} (exit ${rc})" >&2
    exit 2
  fi
done
python3 -I tools/audit_core_toolchain.py judge --today "${today}" --reports "${out}"
