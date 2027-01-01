#!/usr/bin/env bash
set -euo pipefail

branch=$1
title=$2
body_file=$3
label=$4
shift 4

gh auth setup-git
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git checkout -b "${branch}"
git add -- "$@"
git commit -m "${title}"
git push --force origin "${branch}"

gh label create "${label}" > /dev/null 2>&1 || true
number=$(gh pr list --head "${branch}" --state open --json number --jq '.[0].number // empty')
if [ -n "${number}" ]; then
  gh pr edit "${number}" --title "${title}" --body-file "${body_file}" --add-label "${label}"
else
  gh pr create --base main --head "${branch}" --title "${title}" --body-file "${body_file}" --label "${label}"
fi
