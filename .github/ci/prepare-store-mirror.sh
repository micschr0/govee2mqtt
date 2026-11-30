#!/usr/bin/env bash
set -euo pipefail
export LC_ALL=C
umask 077
cd "$(dirname "$0")/../.."

if [[ $# != 6 || $1 != /* || $2 != /* ]]; then
  echo "Usage: $0 NEW_ABSOLUTE_DIRECTORY LOCAL_ABSOLUTE_REPO BASE_SHA BASE_VERSION CANDIDATE_SHA CANDIDATE_VERSION" >&2
  exit 2
fi

output=$1
repo=$2
before_sha=$3
before_version=$4
after_sha=$5
after_version=$6
mirror="$output/qa-store.git"
package=govee2mqtt_security_local

for sha in "$before_sha" "$after_sha"; do
  if [[ ! $sha =~ ^[0-9a-f]{40}$ ]] ||
     [[ $(git -C "$repo" rev-parse --verify "${sha}^{commit}") != "$sha" ]]; then
    echo "Expected a full commit SHA present in the local repository: $sha" >&2
    exit 2
  fi
done
for version in "$before_version" "$after_version"; do
  if [[ ! $version =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}$ ]] ||
     [[ $(date -u -d "${version//./-}" +%Y.%m.%d) != "$version" ]]; then
    echo "Expected a YYYY.MM.DD package version: $version" >&2
    exit 2
  fi
done
if [[ ! $after_version > $before_version ]] || [[ $before_sha == "$after_sha" ]]; then
  echo 'The candidate must be a distinct commit with a version newer than baseline.' >&2
  exit 2
fi
if ! git -C "$repo" merge-base --is-ancestor "$before_sha" "$after_sha"; then
  echo 'The candidate must descend from the baseline commit.' >&2
  exit 2
fi

mkdir -- "$output"
git init -q --bare --initial-branch=main "$mirror"
timeout 90 git --git-dir="$mirror" -c protocol.allow=never -c protocol.file.allow=always \
  fetch --no-tags --no-write-fetch-head -- "$repo" "$before_sha" "$after_sha"

archive_package() {
  local revision=$1 destination=$2 expected_version=$3
  mkdir -- "$destination"
  git --git-dir="$mirror" cat-file -e "$revision:repository.yaml"
  git --git-dir="$mirror" archive "$revision" "$package" | tar -xf - -C "$destination"
  local archived="$destination/$package"
  if ! grep -Fxq "version: \"$expected_version\"" "$archived/config.yaml"; then
    printf 'Package at %s: expected %s in config.yaml.\n' "$revision" "$expected_version" >&2
    return 1
  fi
  grep -Fxq "slug: $package" "$archived/config.yaml"
  grep -Fxq 'ARG CARGO_PROFILE=verification' "$archived/Dockerfile"
  python3 scripts/check-store-source.py --store "$archived"
  (cd "$archived" && sha256sum --strict --quiet -c SHA256SUMS)
  printf 'Verified package %s at %s (content_id %s)\n' "$expected_version" "$revision" \
    "$(jq -er .content_id "$archived/SOURCE.json")"
}

archive_package "$before_sha" "$output/before-package" "$before_version"
archive_package "$after_sha" "$output/after-package" "$after_version"
git --git-dir="$mirror" update-ref refs/heads/baseline "$before_sha"
git --git-dir="$mirror" update-ref refs/heads/candidate "$after_sha"
git --git-dir="$mirror" update-ref refs/heads/main "$before_sha"
