# Forest CRM

[English](README.md) · **简体中文**

[![tests](https://github.com/JasonL111/ForestCRM/actions/workflows/ci.yml/badge.svg)](https://github.com/JasonL111/ForestCRM/actions/workflows/ci.yml)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)

**Forest CRM 是一款离线优先、隐私优先的个人 CRM。** 每人一份 Markdown 笔记，记录你们怎么认识、上次聊了什么、下次要跟进什么。无需注册，也可以完全不用 AI。

目前社区版主要支持 **Linux**。我们会周期性地在 [GitHub Releases](https://github.com/JasonL111/ForestCRM/releases) 发布开源稳定版，不承诺固定的更新频率。

- **今天**　查看该联系的人、临近的生日和还没兑现的约定。
- **[速记](docs/USER-GUIDE.md#速记)**　用文字或语音一次记下几个人的近况，由本地模型分人整理。你逐条核对，确认后再归档。
- **[助手](docs/USER-GUIDE.md#助手)**　会面前，选好要引用的笔记，问一句「上次见面我答应了什么？」也可以不带笔记自由交谈。

![Forest CRM 的 GNOME 版：联系人资料、重要日期和待办](docs/screenshots/forest-gnome-zh-light.png)

## 安装

Linux x86_64 安装包默认使用 GTK 4 和 libadwaita。Qt 界面继续提供兼容支持。

GTK 和 Qt 均须在原生 Wayland 会话中运行。AppImage 启动时会检查系统的 GTK 4 和 libadwaita，系统环境不满足要求时使用随包提供的 GTK 运行库。

- **[AppImage](https://github.com/JasonL111/ForestCRM/releases/download/v2.0.3/forest-2.0.3-x86_64.AppImage)** ([SHA-256](https://github.com/JasonL111/ForestCRM/releases/download/v2.0.3/forest-2.0.3-x86_64.AppImage.sha256)) 内置 Python、PyGObject、GTK 4、libadwaita、设置架构和 GI 类型库，无需安装 GNOME。适用于 glibc 2.39+ 的 x86_64 桌面系统（在 Debian 13 上测试），使用系统字体和显卡驱动。启动命令末尾加 `--qt` 可回退。
- **[Flatpak](https://github.com/JasonL111/ForestCRM/releases/download/v2.0.3/forest-2.0.3-x86_64.flatpak)** ([SHA-256](https://github.com/JasonL111/ForestCRM/releases/download/v2.0.3/forest-2.0.3-x86_64.flatpak.sha256)) 的 GNOME 资料库和导出文件保存在 `~/.var/app/io.github.jasonl111.Forest/data/libraries/`。删除应用数据前，请先备份到其他位置。旧库不会自动迁移。打开外部文件夹用 `flatpak run io.github.jasonl111.Forest --qt`。

从 [v2.0.3 社区版](https://github.com/JasonL111/ForestCRM/releases/tag/v2.0.3) 下载一种安装包和对应的 `.sha256` 文件，保存在同一目录。在该目录运行下方对应的命令。校验失败时请停止安装。

<details>
<summary>AppImage · 下载后直接运行</summary>

```sh
sha256sum -c forest-2.0.3-x86_64.AppImage.sha256 &&
chmod +x forest-2.0.3-x86_64.AppImage &&
./forest-2.0.3-x86_64.AppImage
```

</details>

<details>
<summary>Flatpak · 需要 Flathub 的 GNOME 50 运行时</summary>

```sh
sha256sum -c forest-2.0.3-x86_64.flatpak.sha256 &&
flatpak install --user --bundle forest-2.0.3-x86_64.flatpak &&
flatpak run io.github.jasonl111.Forest
```

Flatpak 版只有 Vulkan 后端。详见 [Flatpak 说明](flatpak/README.md)。

</details>

首次打开时，选择「新建资料库」，点「+」添加联系人。需要 AI 时，再到「设置 › 本地模型」配置模型。

## 隐私与备份

**标准库以明文保存。** 敏感笔记建议使用加密库，并定期[加密导出](docs/USER-GUIDE.md#加密导出和导入)。忘记密码无法找回。

日常使用无需联网，主动下载预设模型时会联网。本地模型在断网沙箱中运行，不能直接读取笔记目录。助手会列出准备发送给模型的笔记，供你检查和取消选择。沙箱无法防范同一账户下的其他恶意程序。

[使用说明](docs/USER-GUIDE.md) · [安全设计](docs/SECURITY-MODEL.md) · [从源码运行](docs/DEVELOPMENT.md#从源码运行) · [开发与测试](docs/DEVELOPMENT.md)

## 源码运行与测试

[安装依赖](docs/DEVELOPMENT.md#从源码运行)后，在源码目录运行 `bin/forest` 默认打开 GTK 4 版。请在窗口中选择**测试资料库的副本**。启动时保留原有 Qt 设置，不会自动打开上次的资料库。运行 `bin/forest --qt` 或 `FOREST_UI=qt bin/forest` 即可切回 Qt。沿用旧命令传入库路径也会启动 Qt。Qt 需要 PySide6。

从 [GNOME smoke](https://github.com/JasonL111/ForestCRM/actions/workflows/gnome-preview.yml) 工作流下载 `forest-linux-gtk4-x86_64`，解开外层 ZIP 后在解压目录执行以下命令。系统需提供 Linux x86_64、/usr/bin/python3.13、对应的 PyGObject、GTK 4 和 libadwaita 1.7 或更新版本。包内附带资料库使用的四项 Python 依赖，PySide6 和本地模型程序需另装。

```sh
sha256sum -c forest-linux.tar.gz.sha256 &&
tar -xzf forest-linux.tar.gz &&
cd forest-linux &&
bin/forest
```

在 KDE Plasma 上，原生 GTK 版默认使用 Cairo，避免部分显卡上出现汉字缺笔和界面残影。可以用 `GSK_RENDERER=gl bin/forest` 临时试用 OpenGL。这只影响本次启动。

## 参与贡献

欢迎提交 [Issue](https://github.com/JasonL111/ForestCRM/issues) 和 Pull Request。请使用虚构资料，避免在截图、日志或测试中暴露真实笔记。界面改动请参阅 [界面设计与验收要求](docs/DEVELOPMENT.md#界面设计与验收)。

## 许可证

[AGPL-3.0-or-later](LICENSE) · [贡献者署名与第三方源码](THIRD_PARTY.md)

<details>
<summary>第三方组件许可证</summary>

随 AppImage 和 Flatpak 分发的第三方组件保留各自的许可证，许可证文本随包附带。

| 组件 | 许可证 |
|---|---|
| Python | PSF-2.0 |
| PyGObject | LGPL-2.1-or-later |
| PySide6 / Shiboken6 / Qt 6 | LGPL-3.0-only |
| [Adwaita 标签页图标](src/forest/gnome/icons/README.md) © [GNOME Project](https://www.gnome.org) | LGPL-3.0-only |
| llama.cpp | MIT |
| bubblewrap | LGPL-2.0-or-later |
| JetBrains Mono | OFL-1.1 |
| 思源黑体（Source Han Sans） | OFL-1.1 |
| PyYAML | MIT |
| cryptography | Apache-2.0 或 BSD-3-Clause |
| cffi | MIT-0 |
| pycparser | BSD-3-Clause |
| libfuse 3（AppImage 运行时） | LGPL-2.1 |
| squashfuse（AppImage 运行时） | BSD-2-Clause |

</details>
