#!/usr/bin/env bash
# Readiness-stage and event cases: real `plan` runs of the engine on copies of
# Cursor-Governance main whose version_source url/field point at real endpoints.
# Usage: variants.sh <core-checkout> <python> <cg-main> <workdir>
set -u
CORE="$1"; PY="$2"; CG="$3"; W="$4"
Q="$CORE/docs/qualification/deployed-readiness-2026-12-12/qualify.py"
mkdir -p "$W"
variant() { # name url field
  local d="$W/$1"; rm -rf "$d"; mkdir -p "$d/.l9" "$d/ops/config"
  cp "$CG/ops/config/memory-binding.json" "$d/ops/config/"; cp "$CG/uv.lock" "$d/"
  sed -e "s#url: https://memory.quantumaipartners.com/readyz#url: $2#" \
      -e "s#field: package_version#field: $3#" "$CG/.l9/bindings.yaml" > "$d/.l9/bindings.yaml"
  grep -E "^      (url|field):" "$d/.l9/bindings.yaml" | sed 's/^ */    /'
}
plan() { # label dir [event-file]
  local label="$1" dir="$2"; shift 2
  printf '### %s\n' "$label"
  if [ $# -gt 0 ]; then
    printf '$ qualify.py --transport curl plan %s --event %s\n' "$dir" "$1"
    printf 'event: %s\n' "$(tr -d '\n' < "$1")"
    ( cd "$CORE" && "$PY" "$Q" --transport curl plan "$dir" --event "$1" 2>&1 )
  else
    printf '$ qualify.py --transport curl plan %s\n' "$dir"
    ( cd "$CORE" && "$PY" "$Q" --transport curl plan "$dir" 2>&1 )
  fi
  echo
}
echo "date: $(date -u +%FT%TZ)"; echo
echo "live readyz: $(curl -sS -m 10 https://memory.quantumaipartners.com/readyz | head -c 120)"; echo
variant non200 https://memory.quantumaipartners.com/does-not-exist package_version
plan "non-200 final status (404 from the live host)" "$W/non200"
variant notjson https://www.example.com/ package_version
plan "malformed JSON (HTML page)" "$W/notjson"
variant missing https://memory.quantumaipartners.com/readyz no_such_field
plan "field missing from the live readyz" "$W/missing"
variant notversion https://memory.quantumaipartners.com/readyz status
plan "field present but not a version (live status=complete)" "$W/notversion"
variant notstring https://memory.quantumaipartners.com/readyz store.healthy
plan "field present but not a string (live store.healthy=true)" "$W/notstring"
variant notag https://memory.quantumaipartners.com/readyz schema_version
plan "a version with no published release in channel v3 (live schema_version=2.2.0)" "$W/notag"
# Events, on CG main as declared (environment: production)
E="$W/events"; mkdir -p "$E"
ev() { # file version tag env [extra-json]
  printf '{"event_type":"l9.deployed.v1","client_payload":{"source_kind":"deployed","repository":"Quantum-L9/l9-graphiti-memory","version":"%s","tag":"%s","image_digest":"sha256:%s","environment":"%s"%s}}\n' \
    "$2" "$3" "$(printf 'e%.0s' $(seq 64))" "$4" "${5:-}" > "$E/$1"
}
ev valid.json 3.4.8 v3.4.8 production
ev mismatch.json 3.4.7 v3.4.7 production
ev replay-old.json 3.4.5 v3.4.5 production
ev env-c1.json 3.4.8 v3.4.8 c1
ev bad-tag.json 3.4.8 v3.4.7 production
ev extra-key.json 3.4.8 v3.4.8 production ',"signature":"x"'
printf '{"event_type":"l9.release.requested.v2","client_payload":{}}\n' > "$E/wrong-type.json"
printf '{"action":"l9.deployed.v1","client_payload":{"source_kind":"deployed","repository":"Quantum-L9/l9-graphiti-memory","version":"3.4.8","tag":"v3.4.8","image_digest":"sha256:abc","environment":"production"}}\n' > "$E/bad-digest-webhook.json"
plan "event: valid, matches live readiness (production)" "$CG" "$E/valid.json"
plan "event: version != live readiness (mismatch)" "$CG" "$E/mismatch.json"
plan "event: stale/replayed (an older deploy, 3.4.5)" "$CG" "$E/replay-old.json"
plan "event: environment c1 (CG declares production)" "$CG" "$E/env-c1.json"
plan "event: schema-invalid, tag != v<version>" "$CG" "$E/bad-tag.json"
plan "event: schema-invalid, unknown key" "$CG" "$E/extra-key.json"
plan "event: schema-invalid, wrong event type" "$CG" "$E/wrong-type.json"
plan "event: schema-invalid digest, webhook form" "$CG" "$E/bad-digest-webhook.json"
