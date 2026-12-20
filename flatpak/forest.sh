#!/bin/sh
# Start forest inside the Flatpak package.
unset DISPLAY
export GDK_BACKEND=wayland QT_QPA_PLATFORM=wayland
export PYTHONPATH=/app/lib/forest
export PYTHONDONTWRITEBYTECODE=1
exec python3 -P -m forest "$@"
