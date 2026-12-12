#!/usr/bin/env bash
# Negative and SSRF cases, run for real against the engine (no mocks).
# Usage: negatives.sh <core-checkout> <python>
set -u
CORE="$1"; PY="$2"; Q="$CORE/docs/qualification/deployed-readiness-2026-12-12/qualify.py"
run() { # label, args...
  local label="$1"; shift
  printf '### %s\n$ qualify.py %s\n' "$label" "$*"
  ( cd "$CORE" && "$PY" "$Q" "$@" 2>&1 ); echo "exit=$?"; echo
}
echo "date: $(date -u +%FT%TZ)"; echo
# Unreachable / deadline
run "unreachable host (NXDOMAIN)" readiness https://readyz.does-not-exist.invalid/readyz
run "overall deadline (0.001 s) on the live endpoint" readiness https://memory.quantumaipartners.com/readyz --deadline 0.001
run "plain http URL" readiness http://memory.quantumaipartners.com/readyz
# SSRF: first URL, real DNS / literal resolution through readiness.check_host
for host in 127.0.0.1 10.0.0.1 169.254.169.254 100.64.0.1 "[64:ff9b::a00:1]" "[::1]" "[fe80::1]" "[fc00::1]" "[fd12:3456::1]" 224.0.0.1 "[ff02::1]" "[::ffff:127.0.0.1]" 0.0.0.0 localhost; do
  run "SSRF first URL https://$host/readyz" readiness "https://$host/readyz"
done
# SSRF: redirect target (Location) for each class, plus a downgrade to http
for host in 127.0.0.1 10.0.0.1 169.254.169.254 100.64.0.1 "[64:ff9b::a00:1]" "[::1]" "[fe80::1]" "[fc00::1]" 224.0.0.1 "[ff02::1]" localhost; do
  run "SSRF redirect to https://$host/x" redirect https://memory.quantumaipartners.com/readyz "https://$host/x"
done
run "redirect downgrade to http" redirect https://memory.quantumaipartners.com/readyz http://memory.quantumaipartners.com/readyz
run "redirect to a public https host (control: followed)" redirect https://memory.quantumaipartners.com/readyz https://memory.quantumaipartners.com/readyz
