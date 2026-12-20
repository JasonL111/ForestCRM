#!/bin/bash
# Private CI session with synthetic data. Check the actual Wayland window and frame.
set -eu
test -z "${DISPLAY:-}"
test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"
trace=$(mktemp)
WAYLAND_DEBUG=client "$@" 2>"$trace" &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" || true; rm -f "$trace"' EXIT
for i in {1..400}; do
    kill -0 "$pid" 2>/dev/null || break
    if grep -Fq 'set_app_id("io.github.jasonl111.Forest")' "$trace" &&
       grep -Fq 'set_title("Forest")' "$trace" &&
       grep -Eq 'wl_surface.*attach\(wl_buffer' "$trace"; then
        sleep 1
        kill -0 "$pid"
        echo "Forest presented a frame on Wayland"
        exit 0
    fi
    sleep 0.1
done
tail -30 "$trace" >&2
exit 1
