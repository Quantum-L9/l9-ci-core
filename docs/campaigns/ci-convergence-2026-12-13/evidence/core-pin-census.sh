#!/usr/bin/env bash
# Org census of every Core (Quantum-L9/l9-ci-core) `uses:` pin, MC-A414 item 4.
# Reproducible: GitHub code search for the workflow files that reference Core,
# then each file read whole at its default-branch head (REST contents where the
# session can read the repository, else the public raw file), then every
# `Quantum-L9/l9-ci-core/<surface>@<ref>` line extracted.
#   census.sh <out.tsv>
# Columns: repository, default_branch, head_sha, workflow, line, surface, ref
set -euo pipefail
out="$1"
here="$(cd "$(dirname "$0")" && pwd)"
gh api -X GET search/code -f q='"Quantum-L9/l9-ci-core/" org:Quantum-L9 path:.github/workflows' \
  -f per_page=100 --jq '.items[]|"\(.repository.full_name)\t\(.path)"' | sort -u >"$here/files.tsv"
printf 'repository\tdefault_branch\thead_sha\tworkflow\tline\tsurface\tref\n' >"$out"
declare -A branch head
while IFS=$'\t' read -r repo path; do
  if [[ -z "${branch[$repo]:-}" ]]; then
    branch[$repo]="$(gh api -X GET search/repositories -f q="repo:$repo" --jq '.items[0].default_branch')"
    head[$repo]="$(git ls-remote "https://github.com/$repo" "refs/heads/${branch[$repo]}" 2>/dev/null | cut -f1)"
    [[ -n "${head[$repo]}" ]] || head[$repo]="$(gh api "repos/$repo/commits/${branch[$repo]}" --jq .sha 2>/dev/null || echo UNKNOWN)"
  fi
  ref="${head[$repo]}"
  if ! text="$(gh api "repos/$repo/contents/$path?ref=$ref" --jq .content 2>/dev/null | base64 -d)" || [[ -z "$text" ]]; then
    text="$(curl --proto =https --proto-redir =https -fsSL "https://raw.githubusercontent.com/$repo/$ref/$path" 2>/dev/null || true)"
  fi
  if [[ -z "$text" ]]; then
    printf '%s\t%s\t%s\t%s\t-\tUNREADABLE\t-\n' "$repo" "${branch[$repo]}" "$ref" "$path" >>"$out"
    continue
  fi
  printf '%s\n' "$text" | grep -nE 'Quantum-L9/l9-ci-core/[^@[:space:]]+@[^[:space:]#]+' |
    sed -E 's#^([0-9]+):.*Quantum-L9/l9-ci-core/([^@[:space:]]+)@([^[:space:]#]+).*#\1\t\2\t\3#' |
    while IFS=$'\t' read -r line surface pin; do
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$repo" "${branch[$repo]}" "$ref" "$path" "$line" "$surface" "$pin" >>"$out"
    done
done <"$here/files.tsv"
echo "files: $(wc -l <"$here/files.tsv")  pins: $(($(wc -l <"$out") - 1))"
