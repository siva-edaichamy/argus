#!/usr/bin/env bash
# One-time rename on the foundation: space terriwatch -> argus, service instances tw-* -> ag-*.
# Renames keep the instances, their credentials and their bindings. Idempotent: skips what is already done.
# Run when the foundation API is reachable (approved by the user 2026-10-23).
set -euo pipefail
ORG=${AG_CF_ORG:-demos}
cf target -o "$ORG" >/dev/null
if cf space terriwatch >/dev/null 2>&1; then
  cf rename-space terriwatch argus
fi
cf target -o "$ORG" -s argus
for svc in rabbit dataflow vlm; do
  if cf service "tw-$svc" >/dev/null 2>&1; then
    cf rename-service "tw-$svc" "ag-$svc"
  fi
done
cf services
