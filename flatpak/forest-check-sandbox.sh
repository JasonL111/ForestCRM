#!/bin/sh
# Check the model's sub-sandbox without a model:
#   flatpak run --command=forest-check-sandbox io.github.jasonl111.Forest
export PYTHONPATH=/app/lib/forest
export PYTHONDONTWRITEBYTECODE=1
exec python3 -m forest.llm.flatpak_check "$@"
