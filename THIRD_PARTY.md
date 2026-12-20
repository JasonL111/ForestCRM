# Forest CRM source and credits

The Community Edition is based on Forest v2.0.1 by JasonL111 (Jason L).
The upstream contributor list also credits Claude and Codex. This edition
updates community documentation, project links and Linux packaging.
The application remains licensed under [AGPL-3.0-or-later](LICENSE).
The [GNOME tab icons](src/forest/gnome/icons/README.md) credit the GNOME
Project and are used under LGPL v3.

## Sources for the Linux packages

The release tag contains the application source, build scripts and installation
instructions. See [AppImage inputs](packaging/sources.txt), the
[Flatpak manifest](flatpak/io.github.jasonl111.Forest.yml) and
[Python dependencies](flatpak/python3-deps.json) for exact downloads and
checksums. Model weights are separate downloads.

- Qt 6, PySide6 and Shiboken are used under LGPL v3. See the
  [Qt source archive](https://download.qt.io/archive/qt/6.12/6.12.1/)
  and [Qt for Python sources](https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=6.12.1).
  The shared libraries can be replaced with compatible builds. For the
  AppImage, extract with `--appimage-extract` and run `squashfs-root/AppRun`.
  For Flatpak, rebuild with the replacement wheels and their checksums.
- The AppImage ships a Wayland build of GTK 4.18.6 from the Debian
  `4.18.6+ds-2` sources listed in [sources.txt](packaging/sources.txt).
  We backported the [upstream DMA-BUF version limit](https://github.com/GNOME/gtk/commit/e2d0ac2691d2936f852cc09d97e7e70ab4646510).
  The [patch](packaging/gtk-dmabuf.patch) is also in `gtk/licenses/`.
  Rebuild with the `gtk-build` stage of the [Dockerfile](packaging/Dockerfile)
  and replace `gtk/lib/libgtk-4.so.1` in the extracted AppImage to use a modified library.
- The AppImage release includes `BUNDLE.json`. Match the recorded package
  versions to [Debian sources](https://snapshot.debian.org/) for the GTK
  runtime and [Ubuntu sources](https://launchpad.net/ubuntu/+source)
  for the launcher libraries, bubblewrap and JetBrains Mono. CPython
  [source releases](https://www.python.org/downloads/source/) correspond
  to the recorded Python version. Python project sources are available
  from the matching release pages on [PyPI](https://pypi.org/).
- To relink the AppImage launcher, use [runtime.c](packaging/runtime/runtime.c)
  and the compiler and linker commands in the runtime stage of the
  [Dockerfile](packaging/Dockerfile). Replace the static libraries in that
  stage, then run `packaging/build.sh` from the tagged checkout.
- The llama.cpp source is in the pinned llama-cpp-python source archive
  under `vendor/llama.cpp`. Its license and third-party notices accompany
  the server. Source Han Sans includes its original OFL notice.
- See [GPL v3](LICENSES/GPL-3), [LGPL v3](LICENSES/LGPL-3) and
  [LGPL v2.1](LICENSES/LGPL-2.1). Additional component notices are in
  the AppImage's `licenses/` and `gtk/licenses/` directories and in
  the Flatpak's `/app/share/licenses/` and Python package metadata.
