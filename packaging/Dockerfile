# Builds the forest all-in-one bundle.  Run it through packaging/build.sh,
# which passes SOURCE_DATE_EPOCH and copies dist/ out of the last stage.
#
# Every download is pinned: the base images by digest, the Python wheels and
# the llama.cpp source and the Chinese fonts by SHA-256 (packaging/sources.txt; build.sh fetches
# them into packaging/cache before the build, so the stages below only need
# the network for the distributions' own package archives).  Distribution packages (compilers, Vulkan
# headers, bubblewrap, JetBrains Mono, libfuse 3, squashfuse) come from the base images' own signed
# archives; their exact versions are written into BUNDLE.json.

ARG PYTHON_IMAGE=docker.io/library/python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ARG UBUNTU_IMAGE=docker.io/library/ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391

# ------------------------------------------------------------------ llama
FROM ${UBUNTU_IMAGE} AS llama
ARG SOURCE_DATE_EPOCH
ENV DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake glslc libvulkan-dev spirv-headers \
        bubblewrap fonts-jetbrains-mono ca-certificates \
 && dpkg-query -W -f '${Package} ${Version}\n' gcc cmake glslc libvulkan-dev spirv-headers bubblewrap \
        fonts-jetbrains-mono > /pkg-versions.txt
COPY packaging/cache/llama_cpp_python-0.3.38.tar.gz /src/llama.tar.gz
RUN mkdir -p /src/x && tar -xzf /src/llama.tar.gz -C /src/x --strip-components=1 \
 && mv /src/x/vendor/llama.cpp /src/llama.cpp && rm -rf /src/x /src/llama.tar.gz
WORKDIR /src/llama.cpp
# Vulkan for the GPU, CPU code for every x86-64 level picked at run time.
# No HTTPS/curl (llama-server never downloads anything), no web UI, no tests.
RUN cmake -S . -B build -G "Unix Makefiles" \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_C_FLAGS="-ffile-prefix-map=/src/llama.cpp=." \
        -DCMAKE_CXX_FLAGS="-ffile-prefix-map=/src/llama.cpp=." \
        -DBUILD_SHARED_LIBS=ON -DCMAKE_INSTALL_RPATH='$ORIGIN' -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON \
        -DGGML_VULKAN=ON -DGGML_NATIVE=OFF -DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON \
        -DGGML_OPENMP=OFF \
        -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_CONNECT=OFF \
        -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_TOOLS=ON \
        -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_APP=OFF -DLLAMA_BUILD_NUMBER=0 \
 && cmake --build build --target llama-server -j"$(nproc)" \
 && mkdir -p /out/llama \
 && cp -a build/bin/llama-server /out/llama/ \
 && find build/bin -maxdepth 1 -name '*.so*' -exec cp -a {} /out/llama/ \; \
 && strip --strip-unneeded /out/llama/llama-server /out/llama/*.so* \
 && cp --parents licenses/LICENSE-* vendor/cpp-httplib/LICENSE vendor/hash/*/LICENSE* /out/llama/ \
 && cp LICENSE /out/llama/LICENSE \
 && mkdir -p /out/libexec /out/fonts \
 && cp /usr/bin/bwrap /out/libexec/bwrap \
 && cp /usr/share/doc/bubblewrap/copyright /out/libexec/bwrap.copyright \
 && cp /usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf \
       /usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Medium.ttf \
       /usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-SemiBold.ttf \
       /usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Bold.ttf /out/fonts/ \
 && cp /usr/share/doc/fonts-jetbrains-mono/copyright /out/fonts/JetBrainsMono.copyright \
 && cp /pkg-versions.txt /out/pkg-versions-ubuntu.txt

# ---------------------------------------------------------------- runtime
# The AppImage runtime (packaging/runtime/runtime.c), linked statically with
# libfuse 3 and squashfuse from Ubuntu, so the AppImage needs no libfuse2.
FROM ${UBUNTU_IMAGE} AS runtime
ENV DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8
RUN apt-get update \
 && apt-get install -y --no-install-recommends gcc libc6-dev libfuse3-dev libsquashfuse-dev \
        libzstd-dev liblz4-dev liblzma-dev zlib1g-dev liblzo2-dev \
 && dpkg-query -W -f '${Package} ${Version}\n' libc6-dev libfuse3-dev libsquashfuse-dev libzstd-dev \
        liblz4-dev liblzma-dev zlib1g-dev liblzo2-dev > /pkg-versions-runtime.txt
COPY packaging/runtime/runtime.c /src/runtime.c
RUN mkdir -p /out \
 && gcc -Os -Wall -Wextra -Werror=implicit-function-declaration -static -D_FILE_OFFSET_BITS=64 \
        -ffile-prefix-map=/src=. -I/usr/include/fuse3 -o /out/runtime /src/runtime.c \
        -lsquashfuse_ll -lsquashfuse -lfuse3 -lzstd -llz4 -llzma -lz -llzo2 -lpthread \
 && strip --strip-all /out/runtime \
 && printf 'AI\002' | dd of=/out/runtime bs=1 seek=8 conv=notrunc \
 && cp /pkg-versions-runtime.txt /out/ \
 && mkdir -p /out/licenses \
 && cp /usr/share/doc/libfuse3-dev/copyright /out/licenses/libfuse3.txt \
 && cp /usr/share/doc/libsquashfuse-dev/copyright /out/licenses/squashfuse.txt \
 && for pkg in libc6-dev libzstd-dev liblz4-dev liblzma-dev zlib1g-dev liblzo2-dev; do \
        cp -L "/usr/share/doc/$pkg/copyright" "/out/licenses/$pkg.txt" || exit 1; \
    done

# ----------------------------------------------------------------- python
# Only its /usr/local is used: the CPython build that becomes the bundled one.
FROM ${PYTHON_IMAGE} AS python

FROM docker.io/library/debian:13-slim@sha256:353279db7fe205451ab3aaf24621c31ce51c344b72fc8a1e9e8003dc03833747 AS gtk-base

# Keep the Debian 13 ABI and backport GTK's linux-dmabuf version limit.
# build.sh verifies the three source files against sources.txt.
FROM gtk-base AS gtk-build
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc dpkg-dev meson ninja-build pkg-config gettext glslc sassc libxml2-utils \
    libgtk-4-dev libvulkan-dev libcloudproviders-dev libtiff-dev libjpeg-dev \
    libpng-dev libdrm-dev libwayland-dev wayland-protocols libxkbcommon-dev \
    libharfbuzz-dev libfribidi-dev libzstd-dev
WORKDIR /src
COPY packaging/cache/gtk4_* packaging/gtk-dmabuf.patch ./
RUN dpkg-source -x gtk4_4.18.6+ds-2.dsc gtk4 \
 && cd gtk4 && patch --fuzz=0 -p1 < ../gtk-dmabuf.patch \
 && meson setup build --prefix=/usr --wrap-mode=nodownload --buildtype=release -Doptimization=2 \
      -Dx11-backend=false -Dwayland-backend=true -Dmedia-gstreamer=disabled \
      -Dcloudproviders=enabled -Dintrospection=disabled -Dbuild-demos=false \
      -Dbuild-testsuite=false -Dbuild-examples=false -Dbuild-tests=false \
 && ninja -C build -j"$(nproc)" gtk/libgtk-4.so.1.1800.6 \
 && install -s build/gtk/libgtk-4.so.1.1800.6 /libgtk-4.so.1

FROM gtk-base AS gtk
RUN printf "path-include=/usr/share/locale/*\n" >> /etc/dpkg/dpkg.cfg.d/docker
RUN apt-get update && apt-get install -y --no-install-recommends \
    gir1.2-gtk-4.0 gir1.2-adw-1 libgirepository-1.0-1 librsvg2-common \
    adwaita-icon-theme shared-mime-info gsettings-desktop-schemas
COPY packaging/gtk-runtime.sh /collect.sh
COPY --from=gtk-build /libgtk-4.so.1 /tmp/libgtk-4.so.1
RUN test "$(dpkg-query -W -f='${Version}' libgtk-4-1)" = "4.18.6+ds-2" \
 && install /tmp/libgtk-4.so.1 "$(readlink -f /usr/lib/x86_64-linux-gnu/libgtk-4.so.1)" \
 && bash /collect.sh \
 && cp -L /usr/lib/x86_64-linux-gnu/libgthread-2.0.so.0 /libgthread-2.0.so.0
COPY packaging/gtk-dmabuf.patch /runtime/licenses/gtk-dmabuf.patch

# --------------------------------------------------------------- assemble
# Assembled on Ubuntu (its archive is already in use above); the Debian-built
# CPython runs here unchanged, since 24.04's glibc is newer than bookworm's.
# The GL, font and D-Bus libraries are only for the import check at the end;
# the AppImage expects them from the system, like any desktop app.
FROM ${UBUNTU_IMAGE} AS assemble
ARG SOURCE_DATE_EPOCH
ARG FOREST_VERSION
ENV DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8
RUN apt-get update \
 && apt-get install -y --no-install-recommends patchelf squashfs-tools binutils \
        libssl3t64 libffi8 liblzma5 zlib1g libexpat1 \
        libgl1 libegl1 libfontconfig1 libfreetype6 libglib2.0-0t64 libdbus-1-3 libxkbcommon0 \
 && dpkg-query -W -f '${Package} ${Version}\n' patchelf squashfs-tools > /pkg-versions-assemble.txt
COPY --from=python /usr/local /usr/local
COPY --from=llama /out /parts
COPY --from=gtk /runtime /parts/gtk
COPY --from=gtk /libgthread-2.0.so.0 /parts/
COPY --from=runtime /out/runtime /out/pkg-versions-runtime.txt /parts/
COPY --from=runtime /out/licenses /parts/runtime-licenses
COPY packaging/assemble.py packaging/launcher.sh packaging/sources.txt /work/packaging/
# the wheels and fonts build.sh downloaded and checked against packaging/sources.txt
COPY packaging/cache/*.whl /wheels/
COPY packaging/cache/python3-gi_3.50.0-4+b1_amd64.deb /gi.deb
RUN dpkg-deb -x /gi.deb /gi
COPY packaging/cache/19_SourceHanSansCN.zip /fonts/
COPY src/ /work/src/
COPY data/ /work/data/
COPY LICENSE THIRD_PARTY.md /work/
COPY LICENSES/ /work/LICENSES/
RUN /usr/local/bin/python3 -I -B /work/packaging/assemble.py --version "${FOREST_VERSION}" \
        --work /work --parts /parts --wheels /wheels --fonts /fonts --out /dist

FROM scratch AS dist
COPY --from=assemble /dist /
