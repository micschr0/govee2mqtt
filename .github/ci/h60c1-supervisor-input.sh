#!/usr/bin/env bash
set -euo pipefail

branch=${1:?QA branch name required}
input=${2:?immutable candidate JSON required}
harness=${3:?exact harness SHA required}
if [[ ! $harness =~ ^[0-9a-f]{40}$ ]]; then
  echo 'Expected a full harness SHA.' >&2
  exit 2
fi
if ! sha=$(jq -er '.sha | strings | select(test("^[0-9a-f]{40}$"))' "$input") ||
   ! version=$(jq -er '.version | strings | select(test("^[0-9]{4}\\.[0-9]{2}\\.[0-9]{2}$"))' "$input") ||
   [[ $(date -u -d "${version//./-}" +%Y.%m.%d) != "$version" ]]; then
  echo 'Set one full candidate SHA and a valid YYYY.MM.DD version in the committed candidate JSON.' >&2
  exit 2
fi

case "$branch" in
  "stable/qa-h60c1-supervisor/upgrade-$sha-$harness") mode=upgrade ;;
  "stable/qa-h60c1-supervisor/discovery-$sha-$harness") mode=discovery ;;
  *) echo 'The QA branch must name the exact candidate SHA, harness SHA and verification mode.' >&2; exit 2 ;;
esac
printf '%s %s %s\n' "$mode" "$sha" "$version"
