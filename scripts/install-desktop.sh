#!/bin/sh
# Install a menu entry for this checkout.  Writes only two files:
#   ~/.local/share/applications/forest.desktop
#   ~/.local/share/icons/hicolor/scalable/apps/forest.svg
# Remove them with:  scripts/install-desktop.sh --uninstall
set -eu
root=$(dirname "$(dirname "$(readlink -f "$0")")")
data=${XDG_DATA_HOME:-$HOME/.local/share}
desktop="$data/applications/forest.desktop"
icon="$data/icons/hicolor/scalable/apps/forest.svg"

if [ "${1:-}" = "--uninstall" ]; then
    rm -f -- "$desktop" "$icon"
    echo "removed $desktop"
    echo "removed $icon"
    exit 0
fi

case "$root" in
    *[!A-Za-z0-9._/-]*) echo "checkout path has spaces or special characters: $root" >&2; exit 1 ;;
esac

mkdir -p -- "$data/applications" "$data/icons/hicolor/scalable/apps"
install -m 0644 -- "$root/data/forest.svg" "$icon"
tmp=$(mktemp "$data/applications/.forest.XXXXXX")
sed "s|@FOREST_BIN@|$root/bin/forest|" "$root/data/forest.desktop.in" > "$tmp"
chmod 0644 "$tmp"
mv -f -- "$tmp" "$desktop"
echo "installed $desktop"
echo "installed $icon"
