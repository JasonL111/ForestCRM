#!/bin/sh
# Build the forest AppImage:  packaging/build.sh
#
# Needs docker or podman, git, python3, curl and sha256sum.  Output:
#   dist/forest-<version>-x86_64.AppImage         the app (one file)
#   dist/forest-<version>-x86_64.AppImage.sha256
#   dist/BUNDLE.json                              what went in, with versions
#
# 1. Downloads the files in packaging/sources.txt into packaging/cache and
#    checks each SHA-256 (a file that does not match is deleted, the build stops).
# 2. Builds packaging/Dockerfile on Ubuntu 24.04 (pinned by digest):
#    llama-server with Vulkan, the AppImage runtime, and the bundle around
#    the official python:3.13 image's CPython (also pinned by digest).
# 3. Copies dist/ out of the image.
#
# The version is the git tag on this commit (packaging/version.py); the
# build writes it into src/forest/_version.py before copying the source.
#
# SOURCE_DATE_EPOCH defaults to the last commit's time, so two builds of the
# same commit write the same timestamps into the image.
set -eu
cd "$(dirname "$(readlink -f "$0")")/.."
root=$(pwd)

if [ -n "${CONTAINER_ENGINE:-}" ]; then engine=$CONTAINER_ENGINE
elif command -v podman >/dev/null 2>&1; then engine=podman
elif command -v docker >/dev/null 2>&1; then engine=docker
else echo "needs docker or podman" >&2; exit 1; fi

: "${SOURCE_DATE_EPOCH:=$(git log -1 --format=%ct 2>/dev/null || date +%s)}"
export SOURCE_DATE_EPOCH
version=$(python3 -I packaging/version.py stamp)
echo "forest $version"

mkdir -p packaging/cache
grep -v '^#' packaging/sources.txt | while read -r sum name url; do
    [ -n "$sum" ] || continue
    f="packaging/cache/$name"
    if [ ! -f "$f" ] || [ "$(sha256sum "$f" | cut -d' ' -f1)" != "$sum" ]; then
        echo "download $name"
        curl -fsSL --retry 3 -o "$f.part" "$url"
        mv -f "$f.part" "$f"
    fi
    if [ "$(sha256sum "$f" | cut -d' ' -f1)" != "$sum" ]; then
        rm -f "$f"
        echo "SHA-256 mismatch: $name" >&2
        exit 1
    fi
done
# only the pinned files may be in the cache, so nothing else reaches the build
for f in packaging/cache/*; do
    grep -q "  $(basename "$f")  " packaging/sources.txt || { echo "unexpected file $f" >&2; exit 1; }
done

rm -rf dist
"$engine" build --network host --target dist --output "type=local,dest=$root/dist" \
    --build-arg SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" --build-arg FOREST_VERSION="$version" \
    -f packaging/Dockerfile .
ls -l dist
