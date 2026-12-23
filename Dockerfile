# @file      Dockerfile
# @brief     Builds the single-container LoopRunner application.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-24
# @version   1.0.0
#
# @details   Includes the app, keyring, GitHub tools, and C++ build tools.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3
FROM node:22-bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       python3 git gh gnome-keyring libsecret-tools dbus-daemon \
       build-essential ca-certificates openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && npm install --global @github/copilot@1.0.129 \
    && mkdir -p /workspace/repo /workspace/worktrees \
    && chown node:node /workspace/worktrees

RUN apt-get update \
    && apt-get install -y --no-install-recommends cmake libgtest-dev \
    && rm -rf /var/lib/apt/lists/*

RUN install -d -m 700 -o node -g node /tmp/looprunner-runtime

WORKDIR /app
COPY app.py ./
COPY looprunner/ ./looprunner/
COPY web/ ./web/
COPY --chmod=755 docker/start.sh /usr/local/bin/looprunner-start

ENV HOME=/home/node \
    XDG_RUNTIME_DIR=/tmp/looprunner-runtime \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ORCHESTRATOR_HOST=0.0.0.0 \
    ORCHESTRATOR_CONTAINER_BIND=1 \
    ORCHESTRATOR_STATE_DIR=/home/node/.local/state/looprunner \
    ORCHESTRATOR_WORKTREE_DIR=/workspace/worktrees
USER node
ENTRYPOINT ["dbus-run-session", "--", "/usr/local/bin/looprunner-start"]
