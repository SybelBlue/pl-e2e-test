#!/usr/bin/env bash

set -euo pipefail

cd /actions-runner

if [[ ! -f .runner ]]; then
    : "${RUNNER_URL:?RUNNER_URL is required}"
    : "${RUNNER_TOKEN:?RUNNER_TOKEN is required for initial registration}"
    : "${RUNNER_NAME:?RUNNER_NAME is required}"

    ./config.sh \
        --labels "${RUNNER_LABELS:-pl-e2e-test}" \
        --name "$RUNNER_NAME" \
        --replace \
        --token "$RUNNER_TOKEN" \
        --unattended \
        --url "$RUNNER_URL" \
        --work _work
fi

unset RUNNER_TOKEN
exec ./run.sh
