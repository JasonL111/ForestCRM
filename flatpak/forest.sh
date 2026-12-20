#!/bin/sh
# Start forest inside the Flatpak package.
export PYTHONPATH=/app/lib/forest
export PYTHONDONTWRITEBYTECODE=1
exec python3 -P -m forest "$@"
