#!/bin/sh
# forest, all-in-one bundle.  Starts the bundled Python on the bundled app.
#
# The bundle ships its own Python, Qt (PySide6) and llama-server.  Nothing
# from the system's Python or Qt is loaded: Python runs isolated (-I: no
# PYTHONPATH, no user site-packages) and Qt's plugin path variables are
# cleared, because plugins built for the system Qt would crash this one.
set -eu
here=$(dirname "$(readlink -f "$0")")
root=$(dirname "$here")

unset PYTHONHOME PYTHONPATH PYTHONSTARTUP QT_PLUGIN_PATH QML2_IMPORT_PATH QML_IMPORT_PATH \
      QT_QPA_PLATFORM_PLUGIN_PATH

# Colours and fonts.  The KDE plugin for Qt is built for the system Qt, so use
# the desktop portal instead: it gives light/dark switching and reads the
# palette and accent from kdeglobals.  File dialogs do not go through the
# portal: its file chooser needs a backend installed on the host, and without
# one nothing opens.  forest uses Qt's own dialog in the bundle
# (src/forest/gui/pickers.py).
case "${QT_QPA_PLATFORMTHEME:-}" in
    ""|kde|KDE) QT_QPA_PLATFORMTHEME=xdgdesktopportal; export QT_QPA_PLATFORMTHEME ;;
esac

# Input method.  The bundle has Qt's own ibus and compose plugins but not
# fcitx's, which is built for the system Qt.  fcitx5 also speaks the ibus
# protocol, and on Wayland Qt can use the compositor's text-input protocol, so
# point Qt there instead of at a plugin it cannot load.
case "${QT_IM_MODULE:-}" in
    fcitx|fcitx5)
        unset QT_IM_MODULE
        if [ -n "${WAYLAND_DISPLAY:-}" ] && [ "${QT_QPA_PLATFORM:-wayland}" != "xcb" ]; then
            QT_IM_MODULES="wayland;ibus"
        else
            QT_IM_MODULES="ibus"
        fi
        export QT_IM_MODULES
        ;;
esac

# Both interfaces use the native Wayland socket. Do not fall back to XWayland.
unset DISPLAY
export GDK_BACKEND=wayland QT_QPA_PLATFORM=wayland

if [ "$#" = 0 ] && [ "${FOREST_UI:-}" != qt ]; then
    # Probe out of process, before the application sees settings or a library.
    # Keep the host and bundled GTK stacks in separate interpreters.
    if GSK_RENDERER=cairo "$root/python/bin/python3.13" -I -B -c 'from forest.bundle import system_gtk_available; raise SystemExit(not system_gtk_available())' 2>/dev/null; then
        exec "$root/python/bin/python3.13" -I -B -m forest
    fi
    exec "$root/python/bin/forest-gtk" -I -B -m forest
fi
exec "$root/python/bin/python3.13" -I -B -m forest "$@"
