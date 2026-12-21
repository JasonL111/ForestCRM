# Forest CRM Community Edition

**English** · [简体中文](README.zh-CN.md)

[![tests](https://github.com/JasonL111/ForestCRM/actions/workflows/ci.yml/badge.svg)](https://github.com/JasonL111/ForestCRM/actions/workflows/ci.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)

**Forest CRM is an offline-first, privacy-first personal CRM.** Keep one Markdown file per person to remember how you met, what you last talked about, and when to follow up. No account required. AI is optional.

The Community Edition currently focuses on **Linux**. We publish stable open-source versions periodically on [GitHub Releases](https://github.com/JasonL111/ForestCRM/releases), with no fixed release schedule.

- **Today** shows who to contact, upcoming birthdays, and promises you still need to keep.
- **[Capture](docs/USER-GUIDE.md#速记)** lets you type or dictate a note about several people. A local model sorts it by person. You review and confirm what gets saved.
- **[Assistant](docs/USER-GUIDE.md#助手)** helps you prepare for a meeting. Select the relevant notes and ask “What did I promise last time?” You can also chat without sharing any notes.

![Forest CRM for GNOME showing a contact’s details, important dates and follow-ups](docs/screenshots/forest-gnome-en-light.png)

## Installation

The Linux x86_64 packages use GTK 4 and libadwaita by default. Qt remains available for compatibility.

A native Wayland session is required for both GTK and Qt. The AppImage checks for compatible system GTK 4 and libadwaita libraries on startup. It uses its bundled GTK stack if the system check fails.

- **[AppImage](https://github.com/JasonL111/ForestCRM/releases/download/v2.0.3/forest-2.0.3-x86_64.AppImage)** ([SHA-256](https://github.com/JasonL111/ForestCRM/releases/download/v2.0.3/forest-2.0.3-x86_64.AppImage.sha256)) bundles Python, PyGObject, GTK 4, libadwaita, schemas and GI typelibs. No GNOME installation is required. Use an x86_64 desktop with glibc 2.39+ (tested on Debian 13), system fonts and graphics drivers. Append `--qt` to use Qt.
- **[Flatpak](https://github.com/JasonL111/ForestCRM/releases/download/v2.0.3/forest-2.0.3-x86_64.flatpak)** ([SHA-256](https://github.com/JasonL111/ForestCRM/releases/download/v2.0.3/forest-2.0.3-x86_64.flatpak.sha256)) stores GNOME libraries and exports in `~/.var/app/io.github.jasonl111.Forest/data/libraries/`. Back them up elsewhere before deleting app data. Open existing external folders with `flatpak run io.github.jasonl111.Forest --qt`. No automatic migration occurs.

Download one package and its matching `.sha256` file from the [v2.0.3 Community Release](https://github.com/JasonL111/ForestCRM/releases/tag/v2.0.3). Run the commands for that format in the download directory. Stop if verification fails.

<details>
<summary>AppImage · Run directly</summary>

```sh
sha256sum -c forest-2.0.3-x86_64.AppImage.sha256 &&
chmod +x forest-2.0.3-x86_64.AppImage &&
./forest-2.0.3-x86_64.AppImage
```

</details>

<details>
<summary>Flatpak · Requires GNOME Platform 50 from Flathub</summary>

```sh
sha256sum -c forest-2.0.3-x86_64.flatpak.sha256 &&
flatpak install --user --bundle forest-2.0.3-x86_64.flatpak &&
flatpak run io.github.jasonl111.Forest
```

The Flatpak build supports Vulkan only. See the [Flatpak guide](flatpak/README.md) (in Chinese).

</details>

On first launch, choose **New Library** and click **+** to add a contact. To use AI, open **Settings › Local model**.

## Privacy and backups

**Standard libraries store notes in plain text.** For sensitive notes, use an encrypted library and make regular [encrypted backups](docs/USER-GUIDE.md#加密导出和导入). Lost passwords cannot be recovered.

Everyday use works offline. Downloading a preset model requires an internet connection. The local model runs in a sandbox with no network access or direct access to your notes folder. Assistant shows which notes it will send to the model so you can exclude any of them. The sandbox cannot protect you from other malicious programs running under your account.

## Running from source and testing

On Linux, `bin/forest` starts GTK 4 by default. See the [source dependencies](docs/DEVELOPMENT.md#从源码运行). Choose a **copy of a test library** in the window. The launcher keeps your Qt settings and does not automatically open your last library. Use `bin/forest --qt` or `FOREST_UI=qt bin/forest` to switch back. Passing a library path still starts Qt. Qt needs PySide6.

The [GNOME smoke](https://github.com/JasonL111/ForestCRM/actions/workflows/gnome-preview.yml) workflow produces `forest-linux-gtk4-x86_64` for testing. Download and unzip the artifact, then run the following commands in the extracted folder. It needs Linux x86_64 with /usr/bin/python3.13, PyGObject for that interpreter, GTK 4 and libadwaita 1.7+. It includes the four pinned Python dependencies for library access. PySide6 and model binaries are separate.

```sh
sha256sum -c forest-linux.tar.gz.sha256 &&
tar -xzf forest-linux.tar.gz &&
cd forest-linux &&
bin/forest
```

On KDE Plasma, the native GTK launcher defaults to Cairo to avoid missing strokes in Chinese text and stale pixels on some graphics drivers. Run `GSK_RENDERER=gl bin/forest` to try OpenGL for one session.

## Documentation (Chinese)

[User guide](docs/USER-GUIDE.md) · [Security model](docs/SECURITY-MODEL.md) · [Run from source](docs/DEVELOPMENT.md#从源码运行) · [Development and testing](docs/DEVELOPMENT.md)

## Contributing

[Issues](https://github.com/JasonL111/ForestCRM/issues) and pull requests are welcome. Use fictional data and keep real notes out of screenshots, logs, and tests. For UI changes, see the [interface design and review guidelines](docs/DEVELOPMENT.md#界面设计与验收) (in Chinese).

## License

[AGPL-3.0-or-later](LICENSE) · [Credits and third-party sources](THIRD_PARTY.md)

<details>
<summary>Third-party licenses</summary>

Components bundled with the AppImage and Flatpak retain their own licenses. Both packages include the license texts.

| Component | License |
|---|---|
| Python | PSF-2.0 |
| PyGObject | LGPL-2.1-or-later |
| PySide6 / Shiboken6 / Qt 6 | LGPL-3.0-only |
| [Adwaita tab icons](src/forest/gnome/icons/README.md) © [GNOME Project](https://www.gnome.org) | LGPL-3.0-only |
| llama.cpp | MIT |
| bubblewrap | LGPL-2.0-or-later |
| JetBrains Mono | OFL-1.1 |
| Source Han Sans | OFL-1.1 |
| PyYAML | MIT |
| cryptography | Apache-2.0 or BSD-3-Clause |
| cffi | MIT-0 |
| pycparser | BSD-3-Clause |
| libfuse 3 (AppImage runtime) | LGPL-2.1 |
| squashfuse (AppImage runtime) | BSD-2-Clause |

</details>
