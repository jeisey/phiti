#!/usr/bin/env bash
# Commit generated data to the default branch, surviving pushes that happen in the meantime.
#
#   commit_data.sh "message" path...
#
# `path...` are the source files this job owns (for example data/requests). site-data/ is derived from
# every job's sources, so after losing a race it is rebuilt on top of the new head rather than merged:
# a textual rebase of generated JSON would conflict, or worse, silently mix two builds. If somebody else
# changed an owned path meanwhile, the job stops instead of overwriting it.
set -euo pipefail

# Everything is inside a function so that bash has read it all before `git reset` replaces this file.
main() {
  local message=$1 branch=${BRANCH:-$(git symbolic-ref --short HEAD)} attempt base ours changed
  shift
  git config user.name "github-actions[bot]"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

  base=$(git rev-parse HEAD) # what this job's data was made from
  commit "$message" "$@"
  for attempt in 1 2 3 4 5 6; do
    [ "$attempt" = 1 ] || sleep $(((attempt - 1) * ${RETRY_SECONDS:-5}))
    if git push -q origin "HEAD:$branch"; then
      echo "Pushed $(git rev-parse --short HEAD) to $branch."
      summary
      exit 0
    fi
    if ! git fetch -q origin "$branch"; then
      echo "Attempt $attempt: could neither push nor fetch."
      continue
    fi
    if [ "$(git rev-parse FETCH_HEAD)" = "$base" ]; then
      echo "Attempt $attempt: push failed although nobody else pushed to $branch."
      continue
    fi
    ours=$(git rev-parse HEAD)
    changed=$(git diff --name-only "$base" FETCH_HEAD -- "$@")
    # Identical content is no conflict: a push can succeed and still report an error.
    if [ -n "$changed" ] && ! git diff --quiet "$ours" FETCH_HEAD -- "$@"; then
      echo "::error::$branch changed files this job was about to write, so nothing was pushed: $(echo "$changed" | head -5 | paste -sd ' '). Run the job again to start from the new version."
      exit 1
    fi
    echo "Attempt $attempt: $branch has moved on, rebuilding on its new head."
    base=$(git rev-parse FETCH_HEAD)
    git reset -q --hard "$base"
    git restore --source="$ours" --staged --worktree -- "$@" # also drops files our run dropped
    python -m pipeline build
    commit "$message" "$@"
  done
  echo "::error::could not push to $branch after 6 attempts"
  exit 1
}

commit() {
  local message=$1
  shift
  git add -A -- "$@" site-data
  if git diff --cached --quiet; then
    echo "Nothing changed, nothing to commit."
    exit 0
  fi
  git commit -q -m "$message"
}

summary() {
  [ -n "${GITHUB_STEP_SUMMARY:-}" ] || return 0
  printf 'Committed `%s`\n\n```\n%s\n```\n' "$(git rev-parse --short HEAD)" "$(git show --stat --format=%s HEAD | tail -15)" >> "$GITHUB_STEP_SUMMARY"
}

main "$@"
