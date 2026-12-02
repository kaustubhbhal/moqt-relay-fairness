# syntax=docker/dockerfile:1
# SPDX-FileCopyrightText: 2026 MoQT Relay Fairness project contributors
# SPDX-License-Identifier: MIT
#
# Linux build of the stock relay and our relay (cumulative patch 0006) with the
# matching load client, for scripts/docker_memory_pair.sh. Build from the repo root:
#   docker build -f docker/Dockerfile -t moqt-memory .
FROM rust:1.90.0-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 openssl procps iproute2 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/moqt
# The repository's .git is copied on purpose: build_variant.py clones the pinned
# vendor/moq-rs submodule and checks the patched tree against the patch file.
COPY . .
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/cache \
    git -C vendor/moq-rs rev-parse HEAD | grep -qx 3b2b584b47e4a18f3a6bf48dc9a665c736743443 \
 && cargo +1.90.0 build --manifest-path vendor/moq-rs/Cargo.toml --release --locked \
      -p moq-relay-ietf --features metrics-prometheus --target-dir /cache/stock \
 && install -D /cache/stock/release/moq-relay-ietf .local/stock/moq-relay-ietf \
 && python3 scripts/build_variant.py --patch patches/0006-bounded-watch-wakers.patch \
      --target-dir /cache/ours --build-client > .local/ours-build.log \
 && sed -n '/^{$/,$p' .local/ours-build.log > .local/ours.json \
 && python3 -m json.tool .local/ours.json > /dev/null
