#!/usr/bin/env bash
# Creates the terriwatch space and its marketplace services. Idempotent: re-runs skip what exists.
# First run 2026-10-22 on the fusion_int foundation (org demos).
set -euo pipefail
ORG=${TW_CF_ORG:-demos}
SPACE=${TW_CF_SPACE:-terriwatch}

cf space "$SPACE" >/dev/null 2>&1 || cf create-space "$SPACE" -o "$ORG"
cf target -o "$ORG" -s "$SPACE"

svc() { cf service "$3" >/dev/null 2>&1 || cf create-service "$1" "$2" "$3"; }
svc p.rabbitmq on-demand-single-node tw-rabbit   # event bus
svc dataflow   standard              tw-dataflow # SCDF server (creates its own relational + messaging proxies)
svc ai-models  gemma4:26b            tw-vlm      # GenAI proxy -> Ollama on the A100
# GemFire: parked until the tile (and its stemcell) is installed.
# Greenplum: user-provided, created by deploy/cf/create_ups.sh from .env (not in git).
cf services
