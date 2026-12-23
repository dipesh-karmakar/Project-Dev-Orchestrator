#!/bin/bash
# @file      start.sh
# @brief     Unlocks the container keyring and starts LoopRunner.
# @author    Dipesh Karmakar <dipesh.karmakar@gmail.com>
# @date      2026-12-24
# @version   1.0.0
#
# @details   Uses an interactive password and an isolated D-Bus session.
#
# @copyright Copyright (c) 2026 Dipesh Karmakar. All rights reserved.
# @license   GPL3

set -euo pipefail
umask 077

if [[ ! -t 0 ]]; then
    echo "An interactive terminal is required to unlock the container keyring." >&2
    exit 1
fi

export XDG_RUNTIME_DIR=/tmp/looprunner-runtime
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

read -rs -p "Container keyring password: " password
echo
if [[ ${#password} -lt 8 ]]; then
    echo "The keyring password must contain at least eight characters." >&2
    exit 1
fi
if [[ ! -f "$HOME/.local/share/keyrings/login.keyring" ]]; then
    read -rs -p "Confirm new keyring password: " confirmation
    echo
    if [[ "$password" != "$confirmation" ]]; then
        unset password confirmation
        echo "The keyring passwords do not match." >&2
        exit 1
    fi
    unset confirmation
fi
if ! printf '%s\n' "$password" | gnome-keyring-daemon --unlock >/dev/null; then
    unset password
    echo "Could not unlock the container keyring." >&2
    exit 1
fi
unset password

if ! printf 'ready\n' | timeout 10s secret-tool store --label="LoopRunner keyring check" \
    service looprunner-container-check account startup; then
    echo "The container keyring is unavailable or locked; check the password." >&2
    exit 1
fi

if ! git config --global --get-all safe.directory | grep -Fxq /workspace/repo; then
    git config --global --add safe.directory /workspace/repo
fi

exec python3 /app/app.py
