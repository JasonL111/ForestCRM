#!/bin/bash
# Run on an isolated Xvfb display and session bus.
set -eu
export GSK_RENDERER=cairo
"$@" &
pid=$!
window=$(timeout 40 xdotool search --sync --onlyvisible --name '^Forest$' | head -1)
test -n "$window"
xprop -id "$window" WM_CLASS | grep -F io.github.jasonl111.Forest
xdotool windowfocus --sync "$window"
xdotool key ctrl+q
timeout 20 tail --pid="$pid" -f /dev/null
wait "$pid"
