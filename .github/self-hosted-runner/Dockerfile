FROM ubuntu:24.04

ARG RUNNER_VERSION=2.337.0
ARG RUNNER_SHA256=9b1dc70626422526e3c94767cf024896beb15da5342a3f4819bf2feac13e0393

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        ca-certificates \
        curl \
        git \
        python3 \
        python3-venv \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1001 --shell /bin/bash runner \
    && mkdir --parents /actions-runner \
    && chown --recursive runner:runner /actions-runner

WORKDIR /actions-runner

RUN curl --fail --location --show-error --silent \
        "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz" \
        --output runner.tar.gz \
    && echo "${RUNNER_SHA256}  runner.tar.gz" | sha256sum --check --strict \
    && tar --extract --gzip --file runner.tar.gz \
    && rm runner.tar.gz \
    && ./bin/installdependencies.sh \
    && chown --recursive runner:runner /actions-runner

COPY --chmod=0755 --chown=runner:runner entrypoint.sh /actions-runner/entrypoint.sh

USER runner

ENTRYPOINT ["/actions-runner/entrypoint.sh"]
