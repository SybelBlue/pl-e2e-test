#!/usr/bin/env bash
# Validate main, optionally bump the package version in its own commit, and
# atomically push HEAD with its annotated tag. The tag triggers trusted PyPI
# publishing in GitHub Actions, which this script finds and watches.
#
#   scripts/release.sh current|patch|minor|major
#   scripts/release.sh --resume-pypi
#
# DRY_RUN=1 performs the full preflight and release checks, then prints every
# mutation instead of changing tracked files, refs, remotes, or workflows.
set -euo pipefail

repository_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
  echo "release.sh must run inside a Git repository." >&2
  exit 1
}
cd "$repository_root"

PUBLISH_WORKFLOW=publish.yml
PUBLISH_RUN_URL=
REMOTE_MAIN_COMMIT=
DRY_RUN=${DRY_RUN:-}
GH_COMMAND=${GH:-gh}
UV_COMMAND=${UV:-uv}
MAKE_COMMAND=${MAKE:-make}
PUBLISH_POLL_ATTEMPTS=${PUBLISH_POLL_ATTEMPTS:-24}
PUBLISH_POLL_INTERVAL=${PUBLISH_POLL_INTERVAL:-5}
PUBLISH_RUNNER=${PUBLISH_RUNNER:-github-hosted}
MODE=${1:-}
[[ $MODE == --resume-pypi || $MODE =~ ^(current|major|minor|patch)$ ]] \
  || { echo "usage: $0 current|patch|minor|major | --resume-pypi" >&2; exit 2; }
[[ $PUBLISH_RUNNER == github-hosted || $PUBLISH_RUNNER == self-hosted ]] \
  || { echo "PUBLISH_RUNNER must be github-hosted or self-hosted." >&2; exit 2; }

version_pattern='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)((a|b|rc)(0|[1-9][0-9]*))?$'

step() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }
run() {
  if [[ -n $DRY_RUN ]]; then
    printf '\033[33m[dry run]\033[0m'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

number_is_greater() {
  local candidate_number=$1 baseline_number=$2
  if (( ${#candidate_number} != ${#baseline_number} )); then
    (( ${#candidate_number} > ${#baseline_number} ))
  else
    [[ $candidate_number > $baseline_number ]]
  fi
}

version_is_newer() {
  local candidate_version=$1 baseline_version=$2

  [[ $candidate_version =~ $version_pattern ]]
  local candidate_parts=("${BASH_REMATCH[@]}")

  [[ $baseline_version =~ $version_pattern ]]
  local baseline_parts=("${BASH_REMATCH[@]}")

  local index
  for index in 1 2 3; do
    if number_is_greater "${candidate_parts[$index]}" "${baseline_parts[$index]}"; then
      return 0
    fi
    if number_is_greater "${baseline_parts[$index]}" "${candidate_parts[$index]}"; then
      return 1
    fi
  done

  local candidate_prerelease=${candidate_parts[5]}
  local candidate_prerelease_number=${candidate_parts[6]}
  local baseline_prerelease=${baseline_parts[5]}
  local baseline_prerelease_number=${baseline_parts[6]}
  local candidate_rank baseline_rank
  case $candidate_prerelease in
    a) candidate_rank=0 ;;
    b) candidate_rank=1 ;;
    rc) candidate_rank=2 ;;
    "") candidate_rank=3 ;;
  esac
  case $baseline_prerelease in
    a) baseline_rank=0 ;;
    b) baseline_rank=1 ;;
    rc) baseline_rank=2 ;;
    "") baseline_rank=3 ;;
  esac

  if (( candidate_rank != baseline_rank )); then
    (( candidate_rank > baseline_rank ))
    return
  fi
  (( candidate_rank != 3 )) \
    && number_is_greater "$candidate_prerelease_number" "$baseline_prerelease_number"
}

consider_version() {
  local candidate=$1
  if [[ $candidate =~ $version_pattern ]] \
    && { [[ -z $latest_version ]] || version_is_newer "$candidate" "$latest_version"; }; then
    latest_version=$candidate
  fi
}

current_version() { "$UV_COMMAND" version --short; }

next_version() {
  "$UV_COMMAND" version --bump "$1" --dry-run --short
}

publish_run_for() {
  local sha=$1 event=$2
  "$GH_COMMAND" run list --workflow "$PUBLISH_WORKFLOW" --commit "$sha" \
    --event "$event" --limit 1 --json databaseId,status,conclusion,url \
    --jq '.[0] | select(.) | "\(.databaseId) \(.status) \(.conclusion) \(.url)"'
}

wait_for_publish() {
  local sha=$1 event=$2 previous_id=${3:-}
  local run_id="" url=""

  step "Waiting for the $PUBLISH_WORKFLOW run for $tag"
  if [[ -n $DRY_RUN ]]; then
    run "$GH_COMMAND" run watch "<run for $tag>" --exit-status --interval 10
    return
  fi

  for ((attempt = 1; attempt <= PUBLISH_POLL_ATTEMPTS; attempt++)); do
    read -r run_id _ _ url <<<"$(publish_run_for "$sha" "$event")" || true
    [[ -n $run_id && $run_id != "$previous_id" ]] && break
    (( attempt < PUBLISH_POLL_ATTEMPTS )) && sleep "$PUBLISH_POLL_INTERVAL"
  done
  [[ -n $run_id && $run_id != "$previous_id" ]] \
    || die "No new $PUBLISH_WORKFLOW run appeared for $tag. Nothing was published.
  Check: https://github.com/$("$GH_COMMAND" repo view --json nameWithOwner --jq .nameWithOwner)/actions/workflows/$PUBLISH_WORKFLOW
  Retry: make publish-pypi"

  PUBLISH_RUN_URL=$url
  echo "  $PUBLISH_RUN_URL"
  if ! "$GH_COMMAND" run watch "$run_id" --exit-status --interval 10; then
    die "Trusted PyPI publishing failed. The release tag was not changed.
  Inspect: $GH_COMMAND run view $run_id --log-failed
  Rerun:   $GH_COMMAND run rerun $run_id
  New run: make publish-pypi"
  fi
}

finish() {
  local repository_url
  repository_url=$("$GH_COMMAND" repo view --json url --jq .url)
  step "Published $tag"
  echo "  PyPI:    https://pypi.org/project/pl-e2e-test/$version/"
  echo "  Git tag: $repository_url/tree/$tag"
  echo "  Actions: $PUBLISH_RUN_URL"
}

preflight_repository() {
  local remote_main
  [[ $(git rev-parse --abbrev-ref HEAD) == main ]] || die "Not on main."
  [[ -z $(git status --porcelain) ]] \
    || die "Working tree is not clean. Commit or stash first."
  git remote get-url origin >/dev/null 2>&1 \
    || die "An origin remote is required for GitHub Actions publishing."
  remote_main=$(git ls-remote --heads origin refs/heads/main) \
    || die "Could not read main from origin."
  REMOTE_MAIN_COMMIT=${remote_main%%[[:space:]]*}
  [[ -n $REMOTE_MAIN_COMMIT ]] || die "origin has no main branch."
  [[ $(git rev-parse HEAD) == "$REMOTE_MAIN_COMMIT" ]] \
    || die "main is not in sync with origin/main. Pull or push first."
  "$GH_COMMAND" auth status >/dev/null 2>&1 \
    || die "gh is not logged in. Run: gh auth login"
  "$GH_COMMAND" workflow view "$PUBLISH_WORKFLOW" >/dev/null 2>&1 \
    || die "$PUBLISH_WORKFLOW is not available on GitHub. Merge it to main first."
}

validate_new_version() {
  local remote_tags local_tag remote_ref
  tag="v$version"

  git rev-parse -q --verify "refs/tags/$tag" >/dev/null \
    && die "Tag $tag already exists locally."
  remote_tags=$(git ls-remote --tags origin 'refs/tags/v*') \
    || die "Could not read release tags from origin."

  latest_version=""
  while IFS= read -r local_tag; do
    consider_version "${local_tag#v}"
  done < <(git tag --list 'v*')
  while read -r _ remote_ref; do
    [[ -n ${remote_ref:-} && $remote_ref != *'^{}' ]] || continue
    [[ $remote_ref != "refs/tags/$tag" ]] || die "Tag $tag already exists on origin."
    consider_version "${remote_ref#refs/tags/v}"
  done <<<"$remote_tags"

  if [[ -n $latest_version ]] && ! version_is_newer "$version" "$latest_version"; then
    die "Version $version must be newer than the latest release, $latest_version."
  fi
}

current=$(current_version)
[[ $current =~ $version_pattern ]] \
  || die "Current project version '$current' is not a supported release version."

if [[ $MODE == --resume-pypi ]]; then
  remote_tag=""
  remote_tag_commit=""
  remote_tag_refs=""
  version=$current
  tag="v$version"
  step "Checking that $tag is ready for PyPI"
  preflight_repository
  remote_tag_refs=$(git ls-remote --tags origin "refs/tags/$tag" "refs/tags/$tag^{}") \
    || die "Could not read tag $tag from origin."
  while read -r tag_sha tag_ref; do
    if [[ $tag_ref == "refs/tags/$tag^{}" ]]; then
      remote_tag_commit=$tag_sha
    elif [[ $tag_ref == "refs/tags/$tag" ]]; then
      remote_tag=$tag_sha
    fi
  done <<<"$remote_tag_refs"
  [[ -n $remote_tag ]] || die "Tag $tag does not exist on origin."
  [[ -n $remote_tag_commit ]] || remote_tag_commit=$remote_tag
  git merge-base --is-ancestor "$remote_tag_commit" "$REMOTE_MAIN_COMMIT" \
    || die "Tag $tag is not reachable from origin/main."

  step "Dispatching trusted PyPI publishing for $tag"
  previous_run_id=""
  if [[ -z $DRY_RUN ]]; then
    read -r previous_run_id _ <<<"$(publish_run_for "$(git rev-parse HEAD)" workflow_dispatch)" || true
  fi
  run "$GH_COMMAND" workflow run "$PUBLISH_WORKFLOW" --ref main \
    -f "release_tag=$tag" -f "runner=$PUBLISH_RUNNER"
  wait_for_publish "$(git rev-parse HEAD)" workflow_dispatch "$previous_run_id"
  [[ -n $DRY_RUN ]] || finish
  exit 0
fi

if [[ $MODE == current ]]; then
  version=$current
  step "Preflight for pre-bumped v$version"
else
  version=$(next_version "$MODE")
  [[ $version =~ $version_pattern ]] \
    || die "uv computed unsupported release version '$version'."
  step "Preflight for v$version ($MODE bump from $current)"
fi
[[ -n $DRY_RUN ]] && echo "  DRY RUN: nothing will be changed."
preflight_repository
validate_new_version

step "Running release checks"
"$MAKE_COMMAND" release-check
[[ -z $(git status --porcelain) ]] \
  || die "The release checks modified the working tree."

if [[ $MODE == current ]]; then
  step "Using pre-bumped $tag without changing HEAD"
else
  step "Bumping to $version"
  run "$UV_COMMAND" version --bump "$MODE"

  step "Committing $tag"
  run git add pyproject.toml uv.lock
  run git commit -m "$tag"
fi

step "Tagging and pushing $tag"
run git tag -a "$tag" -m "$tag"
run git push --atomic origin main "$tag"

if [[ -n $DRY_RUN ]]; then
  echo "  [dry run] The tag push would trigger .github/workflows/$PUBLISH_WORKFLOW."
fi
wait_for_publish "$(git rev-parse HEAD)" push
[[ -n $DRY_RUN ]] || finish
