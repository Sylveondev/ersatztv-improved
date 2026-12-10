#!/usr/bin/env bash
# next minor (vYY.N.0, N resets yearly) so develop builds sort after their base release
set -euo pipefail

sha="${1:?usage: develop-tag.sh <sha>}"
# forks may have no release tags; fall back to the newest released version in CHANGELOG.md
if ! last_release=$(git describe --tags --abbrev=0 --match 'v[0-9]*' --exclude '*-develop' "$sha" 2> /dev/null); then
  root="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
  version=$(sed -n 's/^## \[\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)\].*/\1/p' "$root/CHANGELOG.md" | head -n 1)
  [[ -n "$version" ]] || { echo "no release tag and no released version in CHANGELOG.md" >&2; exit 1; }
  last_release="v${version}"
fi
IFS=. read -r yy n _ <<< "${last_release#v}"
year=$(date -u +%y)
if (( 10#$year > 10#$yy )); then
  base="v${year}.1.0"
else
  base="v${yy}.$((n + 1)).0"
fi
echo "last_release=${last_release}"
echo "tag=${base}-${sha:0:8}-develop"
