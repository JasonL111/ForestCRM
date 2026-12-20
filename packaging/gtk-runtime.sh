#!/bin/bash
# Assemble a relocatable GTK runtime from Debian's signed archive.
set -euo pipefail
lib=/usr/lib/x86_64-linux-gnu
pix=$lib/gdk-pixbuf-2.0/2.10.0
out=/runtime
mkdir -p "$out"/{lib,share/glib-2.0,share/icons,licenses}
# GI loads libraries by soname at runtime. Follow ELF dependencies from the
# bindings, both toolkits and image loaders, keeping the host libc and drivers.
ldd "$lib"/lib{adwaita-1.so.0,gtk-4.so.1,girepository-1.0.so.1} "$pix"/loaders/*.so > /deps
if grep 'not found' /deps; then exit 1; fi
{
    printf '%s\n' "$lib"/lib{adwaita-1.so.0,gtk-4.so.1,girepository-1.0.so.1}
    awk '$2 == "=>" && $3 ~ /^\// {print $3}' /deps
} | sort -u | while read -r file; do
    # Fontconfig must understand the host font rules and cache format.
    case "${file##*/}" in
        libfontconfig.so.*) continue ;;
        libc.so.*|libm.so.*|libdl.so.*|libpthread.so.*|librt.so.*|libresolv.so.*|libgcc_s.so.*|libstdc++.so.*) continue ;;
    esac
    cp -L "$file" "$out/lib/"
done
cp -r "$lib/girepository-1.0" "$out/typelibs"
cp -r "$pix/loaders" "$out/"
sed "s|$pix/loaders/|@LOADERS@/|g" "$pix/loaders.cache" > "$out/loaders.in"
grep -q '@LOADERS@/libpixbufloader_svg.so' "$out/loaders.in"
cp -r /usr/share/glib-2.0/schemas "$out/share/glib-2.0/"
cp -r /usr/share/icons/{Adwaita,hicolor} "$out/share/icons/"
cp -r /usr/share/mime "$out/share/"
for lang in /usr/share/locale/*/LC_MESSAGES; do
    for mo in "$lang"/{gtk40,libadwaita,glib20,gdk-pixbuf}.mo; do
        if [ -f "$mo" ]; then install -Dm644 "$mo" "$out${mo#/usr}"; fi
    done
done
dpkg-query -W -f='${binary:Package} ${Version}\n' > "$out/packages.txt"
for file in /usr/share/doc/*/copyright; do
    cp -L "$file" "$out/licenses/$(basename "$(dirname "$file")").txt"
done
cp -r /usr/share/common-licenses "$out/licenses/"
