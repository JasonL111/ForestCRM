#!/bin/bash
# Run release checks on an isolated native Wayland compositor.
set -eu
unset DISPLAY
export XDG_SESSION_TYPE=wayland WAYLAND_DISPLAY=wayland-0
export GDK_BACKEND=wayland QT_QPA_PLATFORM=wayland
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-$(mktemp -d)}"
mkdir -p -m 700 "$XDG_RUNTIME_DIR"
weston --no-config --backend=headless --idle-time=0 --socket="$WAYLAND_DISPLAY" &
server=$!
trap 'kill "$server" 2>/dev/null || true; wait "$server" || true' EXIT
for i in {1..100}; do
    kill -0 "$server"
    if test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"; then break; fi
    sleep 0.1
done
test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"
dbus-run-session -- "$@"
