#!/usr/bin/env bash

set -euo pipefail

root=$(git rev-parse --show-toplevel)
repository=${RUNNER_REPOSITORY:-PrairieLearn/pl-e2e-test}
host_name=$(hostname -s | tr -cs 'A-Za-z0-9._-' '-')
runner_name=${RUNNER_NAME:-pl-e2e-test-${host_name%-}}
compose_file="$root/.github/self-hosted-runner/compose.yml"
project_name=pl-e2e-test-runner

compose() {
    RUNNER_TOKEN="${RUNNER_TOKEN:-}" \
        RUNNER_NAME="$runner_name" \
        RUNNER_REPOSITORY="$repository" \
        docker compose \
            --file "$compose_file" \
            --project-name "$project_name" \
            "$@"
}

require_docker() {
    if docker info >/dev/null 2>&1; then
        return
    fi

    if [[ "$(uname -s)" == Darwin && -d /Applications/Docker.app ]]; then
        echo "Docker Desktop is not running; starting it..."
        open -gja Docker
        for _ in {1..60}; do
            if docker info >/dev/null 2>&1; then
                echo "Docker Desktop is ready."
                return
            fi
            sleep 2
        done
    fi

    echo "Docker is not running. Start Docker Desktop and try again." >&2
    exit 1
}

runner_json() {
    gh api "repos/$repository/actions/runners" \
        --jq ".runners[] | select(.name == \"$runner_name\") | {id, name, status, busy, labels: [.labels[].name]}"
}

runner_is_online() {
    local json
    json=$(runner_json 2>/dev/null) || return 1
    [[ "$json" == *'"status":"online"'* ]]
}

container_is_running() {
    [[ -n "$(compose ps --status running --quiet runner)" ]]
}

wait_for_runner() {
    local attempts=${1:-30}
    local attempt

    for ((attempt = 0; attempt < attempts; attempt++)); do
        if runner_is_online; then
            return 0
        fi
        sleep 1
    done
    return 1
}

register_runner() {
    local token
    token=$(gh api \
        --method POST \
        "repos/$repository/actions/runners/registration-token" \
        --jq .token)
    compose down --remove-orphans
    RUNNER_TOKEN="$token" compose up --build --detach --remove-orphans
}

remove_registration() {
    local runner_ids
    runner_ids=$(gh api "repos/$repository/actions/runners" \
        --jq ".runners[] | select(.name == \"$runner_name\") | .id")
    for runner_id in $runner_ids; do
        gh api --method DELETE "repos/$repository/actions/runners/$runner_id"
    done
}

report_start_failure() {
    echo "Runner did not come online within 30 seconds." >&2
    compose logs --tail 100 runner >&2
    exit 1
}

case "${1:-}" in
    build)
        require_docker
        compose build runner
        ;;
    start)
        require_docker
        register_runner
        wait_for_runner 30 || report_start_failure
        echo "Runner $runner_name is online."
        ;;
    ensure)
        require_docker
        if container_is_running && runner_is_online; then
            echo "Runner $runner_name is already online."
            exit 0
        fi

        if [[ -n "$(compose ps --all --quiet runner)" ]]; then
            if compose start runner && wait_for_runner 30; then
                echo "Runner $runner_name is online."
                exit 0
            fi
        fi

        echo "Rebuilding and registering runner $runner_name..."
        register_runner
        wait_for_runner 30 || report_start_failure
        echo "Runner $runner_name is online."
        ;;
    stop)
        require_docker
        compose stop
        echo "Runner $runner_name is stopped and remains registered."
        ;;
    remove)
        require_docker
        compose down --remove-orphans
        remove_registration
        echo "Runner $runner_name was removed locally and from GitHub."
        ;;
    clean)
        require_docker
        compose down --rmi all --volumes --remove-orphans
        remove_registration
        echo "Runner registration, container, image, volume, and network were removed."
        ;;
    status)
        require_docker
        compose ps
        runner_json
        ;;
    logs)
        require_docker
        compose logs --follow runner
        ;;
    *)
        echo "Usage: $0 {build|start|ensure|stop|remove|clean|status|logs}" >&2
        exit 2
        ;;
esac
