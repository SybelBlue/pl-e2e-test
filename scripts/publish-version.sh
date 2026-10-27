#!/usr/bin/env bash

set -euo pipefail

version="${1:-}"
remote="${2:-origin}"
uv_command="${UV:-uv}"
python_version="${PYTHON_VERSION:-3.13}"
allow_prebumped_version="${ALLOW_PREBUMPED_VERSION:-0}"
version_pattern='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)((a|b|rc)(0|[1-9][0-9]*))?$'

number_is_greater() {
  local candidate_number="$1"
  local baseline_number="$2"

  if (( ${#candidate_number} != ${#baseline_number} )); then
    (( ${#candidate_number} > ${#baseline_number} ))
  else
    [[ "${candidate_number}" > "${baseline_number}" ]]
  fi
}

version_is_newer() {
  local candidate_version="$1"
  local baseline_version="$2"

  [[ "${candidate_version}" =~ ${version_pattern} ]]
  local candidate_major="${BASH_REMATCH[1]}"
  local candidate_minor="${BASH_REMATCH[2]}"
  local candidate_patch="${BASH_REMATCH[3]}"
  local candidate_prerelease="${BASH_REMATCH[5]}"
  local candidate_prerelease_number="${BASH_REMATCH[6]}"

  [[ "${baseline_version}" =~ ${version_pattern} ]]
  local baseline_major="${BASH_REMATCH[1]}"
  local baseline_minor="${BASH_REMATCH[2]}"
  local baseline_patch="${BASH_REMATCH[3]}"
  local baseline_prerelease="${BASH_REMATCH[5]}"
  local baseline_prerelease_number="${BASH_REMATCH[6]}"

  local candidate_part baseline_part
  for part in major minor patch; do
    candidate_part="candidate_${part}"
    baseline_part="baseline_${part}"
    if number_is_greater "${!candidate_part}" "${!baseline_part}"; then
      return 0
    fi
    if number_is_greater "${!baseline_part}" "${!candidate_part}"; then
      return 1
    fi
  done

  local candidate_rank baseline_rank
  case "${candidate_prerelease}" in
    a) candidate_rank=0 ;;
    b) candidate_rank=1 ;;
    rc) candidate_rank=2 ;;
    "") candidate_rank=3 ;;
  esac
  case "${baseline_prerelease}" in
    a) baseline_rank=0 ;;
    b) baseline_rank=1 ;;
    rc) baseline_rank=2 ;;
    "") baseline_rank=3 ;;
  esac

  if (( candidate_rank != baseline_rank )); then
    if (( candidate_rank > baseline_rank )); then
      return 0
    fi
    return 1
  fi
  if (( candidate_rank == 3 )); then
    return 1
  fi
  number_is_greater "${candidate_prerelease_number}" "${baseline_prerelease_number}"
}

consider_version() {
  local candidate_version="$1"
  if [[ "${candidate_version}" =~ ${version_pattern} ]] \
    && version_is_newer "${candidate_version}" "${latest_version}"; then
    latest_version="${candidate_version}"
  fi
}

if [[ -z "${version}" ]]; then
  echo "Usage: make publish-version VERSION=X.Y.Z [REMOTE=origin] [ALLOW_PREBUMPED_VERSION=1]" >&2
  exit 2
fi

if [[ "${allow_prebumped_version}" != 0 && "${allow_prebumped_version}" != 1 ]]; then
  echo "ALLOW_PREBUMPED_VERSION must be 0 or 1." >&2
  exit 2
fi

if [[ ! "${version}" =~ ${version_pattern} ]]; then
  echo "Version must look like X.Y.Z, X.Y.ZaN, X.Y.ZbN, or X.Y.ZrcN (without a leading v)." >&2
  exit 2
fi

repository_root="$(git rev-parse --show-toplevel 2>/dev/null)" || {
  echo "publish-version must run inside a Git repository." >&2
  exit 1
}
cd "${repository_root}"

if [[ -n "$(git status --porcelain)" ]]; then
  echo "The working tree must be clean before publishing a version." >&2
  exit 1
fi

branch="$(git symbolic-ref --quiet --short HEAD)" || {
  echo "A version cannot be published from a detached HEAD." >&2
  exit 1
}

if ! git remote get-url "${remote}" >/dev/null 2>&1; then
  echo "Git remote '${remote}' does not exist." >&2
  exit 1
fi

current_version="$("${uv_command}" version --short)"
if [[ ! "${current_version}" =~ ${version_pattern} ]]; then
  echo "Current project version '${current_version}' is not supported by publish-version." >&2
  exit 1
fi

remote_tags="$(git ls-remote --tags "${remote}" 'refs/tags/v*')" || {
  echo "Could not read release tags from Git remote '${remote}'." >&2
  exit 1
}

tag="v${version}"
tag_exists=false
latest_version="${current_version}"
while IFS= read -r local_tag; do
  if [[ "${local_tag}" == "${tag}" ]]; then
    tag_exists=true
  fi
  consider_version "${local_tag#v}"
done < <(git tag --list 'v*')
while read -r _ remote_ref; do
  [[ -n "${remote_ref:-}" && "${remote_ref}" != *'^{}' ]] || continue
  if [[ "${remote_ref}" == "refs/tags/${tag}" ]]; then
    tag_exists=true
  fi
  consider_version "${remote_ref#refs/tags/v}"
done <<< "${remote_tags}"

use_prebumped_version=false
if ! version_is_newer "${version}" "${latest_version}"; then
  if [[ "${allow_prebumped_version}" == 1 \
    && "${version}" == "${current_version}" \
    && "${latest_version}" == "${current_version}" \
    && "${tag_exists}" == false ]]; then
    use_prebumped_version=true
  else
    echo "Version ${version} must be newer than the latest version, ${latest_version}." >&2
    exit 1
  fi
fi

if [[ "${use_prebumped_version}" == true ]]; then
  local_commit="$(git rev-parse HEAD)"
  remote_branch="$(git ls-remote --heads "${remote}" "refs/heads/${branch}")" || {
    echo "Could not read branch ${branch} from Git remote '${remote}'." >&2
    exit 1
  }
  remote_commit="${remote_branch%%[[:space:]]*}"

  if [[ -n "${remote_commit}" ]]; then
    if [[ "${local_commit}" == "${remote_commit}" ]]; then
      echo "Version ${version} is already present on ${remote}/${branch}; the prebumped-version bypass requires an unpushed commit." >&2
      exit 1
    fi
    if ! git cat-file -e "${remote_commit}^{commit}" 2>/dev/null; then
      git fetch --quiet --no-tags "${remote}" "refs/heads/${branch}"
    fi
    if ! git merge-base --is-ancestor "${remote_commit}" "${local_commit}"; then
      echo "The local ${branch} branch is not ahead of ${remote}/${branch}; refusing the prebumped-version bypass." >&2
      exit 1
    fi
  fi
fi

"${uv_command}" python install "${python_version}"
"${uv_command}" sync --locked --python "${python_version}"
"${uv_command}" run --python "${python_version}" pytest
"${uv_command}" run --python "${python_version}" pyright
"${uv_command}" run --python "${python_version}" ruff check .
"${uv_command}" run --python "${python_version}" ruff format --check .

if [[ -n "$(git status --porcelain)" ]]; then
  echo "The checks modified the working tree; refusing to include those changes in the release." >&2
  exit 1
fi

if [[ "${use_prebumped_version}" == false ]]; then
  "${uv_command}" version "${version}"
fi
"${uv_command}" build --no-sources
"${uv_command}" run --python "${python_version}" python scripts/smoke_dist.py

git diff --check
if [[ "${use_prebumped_version}" == false ]]; then
  git add pyproject.toml uv.lock
  git commit -m "Release ${tag}"
fi
git tag --annotate "${tag}" --message "Release ${tag}"
git push --atomic "${remote}" "HEAD:refs/heads/${branch}" "refs/tags/${tag}"

echo "Published ${tag}; the tag push will start the PyPI workflow."
