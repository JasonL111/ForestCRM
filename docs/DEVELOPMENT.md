# 开发说明

## 从源码运行

Linux 默认从 GTK 4 资料库选择页启动。请为 `/usr/bin/python3` 安装 Python 3.13 或更新版本、PyGObject、GTK 4、libadwaita 1.7+、PyYAML 和支持 Argon2id 的 cryptography。可先检查系统 Python 能否加载这些依赖。

```sh
/usr/bin/python3 -I - <<'PYTHON'
import gi, yaml
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk
assert (Adw.get_major_version(), Adw.get_minor_version()) >= (1, 7)
PYTHON
bin/forest
```

只在本次启动使用 Qt 可运行 `bin/forest --qt`。在当前终端执行 `export FOREST_UI=qt` 可让后续启动都走 Qt，执行 `unset FOREST_UI` 恢复默认。旧的库目录参数仍走 Qt。GTK 通过文件选择器打开资料库，不接受路径参数，也不会在依赖缺失时悄悄用 Qt 重开上一次的库。

openSUSE 的 Qt 退路和测试依赖可从系统软件源安装。

```sh
sudo zypper install python313-pyside6 python313-PyYAML python313-cryptography python313-pytest
bin/forest --qt
```

本地模型还需要 `bubblewrap`、`libseccomp2` 和提供 `/usr/bin/llama-server` 的 `llamacpp` 包。`bin/forest` 设置了 `PYTHONDONTWRITEBYTECODE=1`，运行时不会在仓库里生成 `__pycache__`。

开发和试用时请用测试库的副本，不要直接用真实的库：

```sh
demo=$(mktemp -d)
cp -r tests/fixtures/library/people tests/fixtures/library/_template.md "$demo/"
echo "$demo"
bin/forest
```

请在打开资料库对话框选择上面打印的文件夹。测试库里的四个人物都是虚构的。测试库的日期在 2027 年，想看「今天」页的效果可以用环境变量固定「今天」（只对这次启动有效，不写入设置）：

```sh
FOREST_TODAY=2027-03-05 bin/forest --qt "$demo"
```

想在不碰真实文件的情况下试卸载，可以指定一个临时主目录：

```sh
mkdir -p /tmp/forest-home
HOME=/tmp/forest-home XDG_CONFIG_HOME=/tmp/forest-home/.config \
XDG_DATA_HOME=/tmp/forest-home/.local/share XDG_STATE_HOME=/tmp/forest-home/.local/state \
bin/forest
```

## 界面设计与验收

### GNOME 界面

Linux 原生界面遵循 [GNOME HIG](https://developer.gnome.org/hig/)，兼容 libadwaita 1.7。使用系统字体、配色和标准组件。检查中英文、键盘、Orca、360px 窄窗、宽窗、150% 字号及浅色、深色和高对比。记录实机与虚拟显示器各自覆盖的场景，包含锁库和清除敏感内容的验证结果。

### Qt 界面

Qt 冻结功能开发。保留 `--qt` 与 `FOREST_UI=qt`，维护安全、数据兼容和已有行为。Linux 新功能只在 GNOME 界面实现。

Qt 界面采用 [Apple Human Interface Guidelines（HIG）](https://developer.apple.com/design/human-interface-guidelines/)。桌面界面从 [Designing for macOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-macos/) 和 [Design principles](https://developer.apple.com/design/human-interface-guidelines/design-principles) 开始，具体控件查对应的官方章节。新功能、旧页面改版、对话框及空白、加载、错误状态都适用。安全和隐私优先，视觉与交互质量属于交付要求。

### 设计时查什么

| 设计问题 | Apple HIG | 在 Forest 中的应用 |
| --- | --- | --- |
| 先看什么，哪些内容属于同一组 | [Layout](https://developer.apple.com/design/human-interface-guidelines/layout)、[Typography](https://developer.apple.com/design/human-interface-guidelines/typography) | 用留白、对齐、缩进和字重表达层级。人物名、类目、字段值、来源依次区分。窗口放大时限制书写宽度。 |
| 什么时候显示操作 | [Disclosure controls](https://developer.apple.com/design/human-interface-guidelines/disclosure-controls)、[Buttons](https://developer.apple.com/design/human-interface-guidelines/buttons) | 突出当前任务，按需展开细节。全选和取消全选共用按钮。冲突、删除和数据去向始终明确。 |
| 如何适应深浅外观和不同输入方式 | [Color](https://developer.apple.com/design/human-interface-guidelines/color)、[Accessibility](https://developer.apple.com/design/human-interface-guidelines/accessibility) | 使用语义颜色，保留文字对比度和键盘焦点。警告和选中状态同时提供文字或形状提示。 |
| 如何保护私人内容 | [Privacy](https://developer.apple.com/design/human-interface-guidelines/privacy)、[Motion](https://developer.apple.com/design/human-interface-guidelines/motion) | 明示模型引用范围及写入结果。锁库时立即隐藏敏感内容，动画不得延迟锁定。 |

### 在 Linux 和 Qt 中落实

使用 PySide6 原生控件和系统键盘习惯，复用 `src/forest/gui/theme.py` 的主题和共享样式。HIG 中依赖 Apple 平台的 API、字体、图标和材质按用途适配。现有字号、间距、圆角和色值属于 Forest 的实现选择，随字体、缩放和内容调整。安全约束见[安全设计](SECURITY-MODEL.md)，不得为视觉效果放宽权限、绕开确认或新增敏感数据副本。

以速记为例，书写时居中显示一个宽度受限的输入区，保留留白。只有整理出建议后才展开核对栏。核对时原文与建议可对照，按人物和类目分组。「人情往来」作为分组标题，「收礼」作为类型值，与内容、日期、金额和备注对齐。来源文字保持可读。重试、忽略和确认的影响应清楚可见。

### Forest 的共用规则

以下规则由 HIG 落到 Forest，所有页面共用。共享样式在 `theme.py`，共享控件在 `widgets.py` 和 `dialogs.py`，不要在页面里另写一套。

- **层级**：每页一个页面标题（`#Display`），区块标题用 `#CardTitle`，字段名用 `#FieldLabel`，说明用 `#Hint`。同一层级在各页面大小、字重和位置一致。字体保留 JetBrains Mono 和思源黑体，等宽字体在长文本处限制书写宽度。
- **颜色**：只用 `Tokens` 里的语义颜色，深浅外观各自检查对比度。红色（`danger`）只表示删除、移除等破坏性操作和错误。状态同时用文字表达，不只靠颜色；错误提示用 `tone="error"`，并放在出错的字段旁边。
- **焦点与选中**：键盘焦点统一为 2 px 强调色描边。列表选中行在列表有焦点时填强调色，没有焦点时用灰色。不可用的控件变暗（`tertiary`），按钮外观不能让人误以为可点。
- **控件**：数值用 `widgets.Stepper`，固定选项用 `ChevronCombo`，开关用 `Switch`。卡片字段经 `_Card.add_row` 添加，标签会成为字段的无障碍名称；自绘或图标按钮要另设 `setAccessibleName`。
- **对话框与提醒**：按钮靠右排列，主操作在最右并设为默认，「取消」紧挨在它左边，永远不是默认。破坏性按钮标红且不设为默认。按钮写成动词（「删除」「解锁」），不用「好」「是」；需要再输入或会打开窗口的命令末尾加「…」。Esc 取消，Return 执行默认操作，打开时焦点落在第一个要填的字段上。
- **撤销优先于确认**：能撤销的操作（删除一条跟进、往来、标签、提醒）直接执行并给出撤销条，不弹确认框。无法撤销的操作（清空回收站、卸载、覆盖文件）才确认，并写明后果。
- **菜单与键盘**：每个命令都能从菜单栏找到并显示快捷键。设置集中在一个窗口，用 Ctrl+, 打开。Tab 顺序跟视觉顺序一致，Esc 也能停止正在进行的生成或整理。
- **文案**：英文的按钮、菜单项、窗口和区块标题用标题式大写（Title Case），说明和提示用句子式大写。产品名统一写「Forest CRM」，加密用的秘密统一叫「密码 / password」。先说结果和下一步，不写实现细节。

### 界面改动的验收

- 在 PR 中列出适用的 HIG 章节，说明改动如何帮助用户完成当前任务。涉及平台差异时说明适配理由。
- 用虚构资料实际渲染相关状态，检查中文、英文、深浅外观、窄窗口和放大字体。关注长姓名、长译文、空值是否挤压、截断或错列。
- 用键盘走完操作，检查焦点、取消、错误恢复和主操作。涉及隐私时验证锁库、切库及异步返回后不会重新显示旧资料。
- 对可回归的行为和布局关系补测试。检查标题和正文的相对层级、同列位置、控件可见性，避免把某台机器上的像素值写成跨平台断言。按下文运行相关测试，如实列出未验证的环境。

## 测试

在仓库根目录运行：

```sh
python3 -B -m pytest
```

- 界面测试使用 Qt 的 offscreen 模式，不会弹出窗口，也不需要 pytest-qt。没有安装 PySide6 时界面测试自动跳过。
- 加密相关的测试需要 `python313-cryptography`，并要求它支持 Argon2id（OpenSSL 3.2 及以上）。可以这样确认：

  ```sh
  python3 -c "from cryptography.hazmat.primitives.kdf.argon2 import Argon2id as A; import os; A(salt=os.urandom(16), length=32, iterations=3, lanes=4, memory_cost=262144).derive(b'x'*12); print('Argon2id OK')"
  ```

- 沙箱测试会真的用 bwrap 建立沙箱。bwrap 无法建立沙箱的机器（比如部分容器）上，这几项会显示为 skipped，其余沙箱测试改用 `tests/fake_bwrap.py` 运行。
- 测试只使用 `tests/fixtures/library/` 里的虚构人物，并且都在临时目录的副本上进行。`-B` 加上 pytest 配置里的 `-p no:cacheprovider`，跑完不会在仓库里留下缓存文件。

CI（`.github/workflows/ci.yml`）在每次推送和 Pull Request 时运行完整测试，使用真正的 bubblewrap，任何测试被跳过都算失败。只改 Markdown 或图片的推送和 Pull Request 不运行这套测试；`src/`、`data/`、`tests/` 和 `.github/` 下的这类文件仍会触发，因为应用和测试会读取其中的图标和测试数据。

## 打包

### 原生 GTK 测试包

`.github/workflows/gnome-preview.yml` 用本次检出的代码和经哈希校验的 Python 依赖生成 x86_64 测试压缩包。它用系统的 `/usr/bin/python3.13` 和 PyGObject。CI 解压后在隔离的 Xvfb 和 D-Bus 会话中核对窗口与进程的应用 ID，并按 Ctrl+Q 退出。测试包保留七天，包含源码、依赖的许可证、虚构测试联系人和构建提交号 `REVISION`。它不触发发布。

AppImage 和 Flatpak 默认启动 GNOME。Flatpak 的 GTK 界面只在应用数据目录内创建和打开资料库。[GNOME 文档门户验收](../flatpak/GNOME-PORTAL-LIBRARY-ACCEPTANCE.md)通过前，外部目录继续使用 Qt。不要为测试添加文件系统授权。测试人员可在源码目录执行 `PYTHONPATH=src python3 -B tests/gnome_demo.py`，使用临时虚构资料库。此脚本不进入原生测试包。独立的 Preview Flatpak 使用本地源码和虚构联系人，见[测试说明](../flatpak/README-GNOME-PREVIEW.md)。

### AppImage

需要 docker 或 podman，在仓库根目录运行：

```sh
packaging/build.sh
```

脚本先下载 `packaging/sources.txt` 里固定版本的 wheel 和 llama.cpp 源码并核对 SHA-256（缓存在 `packaging/cache/`，不进 Git），然后在固定摘要的 Ubuntu 24.04 和 python:3.13 镜像里编译 llama-server 和 AppImage 运行时（`packaging/runtime/runtime.c`，静态链接 libfuse3 和 squashfuse），装配后打成 squashfs。时间戳取最后一次提交的时间。

输出在 `dist/`：AppImage、它的 `.sha256`，以及记录各组件版本和来源的 `BUNDLE.json`。各组件的许可证文本放在 AppImage 内的 `licenses/` 目录。第一次构建要编译 llama.cpp，需要十几分钟；之后有缓存。

AppImage 的组成：Python 3.13、PyGObject、PySide6/Qt 6、PyYAML、cryptography、llama-server（Vulkan）、bubblewrap、JetBrains Mono 和思源黑体（简体中文子集的 Regular、Medium、Bold）。有 FUSE 3（`fusermount3`）时直接挂载运行；没有时先解到 `$TMPDIR` 的临时目录，退出时删除，启动会慢几秒。

AppImage 从固定镜像的 Debian 13 签名软件源收集 GTK 4、libadwaita、GI 类型库、图标主题、翻译和运行库。PyGObject 来自固定哈希的 Debian 软件包。正式包只使用原生 Wayland。AppImage 启动时用独立进程检查系统 GTK 4.18+ 和 libadwaita 1.7+ 能否初始化。检查通过时使用系统库及配套的类型信息，否则使用包内 GTK。包内 GTK 专用解释器使用相对 RPATH，Qt、外部程序和模型不继承这条搜索路径。CI 在未安装 GTK 4 和 libadwaita 的 Debian 13 容器中检查实际加载路径、图标、资料库和 Qt 回退。保留系统的 glibc（当前要求 2.39+）、图形驱动、字体及桌面服务。

### Flatpak

见 [flatpak/README.md](../flatpak/README.md)。

### GitHub Actions

- 改动 `src/forest/` 或 `data/` 时两种包都会构建。在独立的 Weston 会话中验证 Wayland 窗口首帧、加密库读写和锁定，以及 Qt 的 Wayland 后端。
- 改动 `packaging/` 或 `flatpak/` 时，CI 会试打对应的包。也可以在 Actions 里手动运行 `appimage` 或 `flatpak`，产物保留 7 天。
- AppImage 的检查用包里的 Python、bubblewrap 和模型启动参数运行 `llama-server --version`，再模拟找不到 bubblewrap，确认模型不会启动。
- Flatpak 的检查安装刚生成的单文件包，在子沙箱里运行设备检查，并验证多给网络或设置目录时会拒绝运行。
- 这些检查都不需要下载模型，也不验证真机 GPU 的推理。

## 发布

发布前由维护者确认。先使用 GNOME smoke 的压缩包和旧版资料库副本验证启动、手动打开、读写、锁库及 Qt 回退。核对旧设置和笔记内容，记录实际测试的平台。当前发布流程生成 GNOME AppImage 和 GNOME Flatpak，均保留 Qt 回退，原生 GTK 压缩包仅用于 Actions 测试。

版本号只写在 git 标签里，仓库里没有要手改的版本号。在 main 的最新提交上打标签并推送：

```sh
git tag v1.2.0
git push origin v1.2.0
```

`packaging/version.py` 从标签读出版本（`v1.2.0` → `1.2.0`），AppImage 和 Flatpak 的文件名、`BUNDLE.json`、`forest.__version__` 和 Flatpak metainfo 的 `<release>` 都用它，构建时自动写入。不在标签上的构建用 `git describe` 的结果（如 `1.2.0-3-gabc1234`），CI 的浅克隆里没有标签时是 `0.0.0-gabc1234`。

`.github/workflows/release.yml` 先检查标签是否是 `v1.2.3` 或 `v1.2.3-rc1` 这样的版本，再运行测试，并行构建两种包，核对哈希后创建 GitHub Release，包含 AppImage、Flatpak、各自的校验文件和 `BUNDLE.json`。带连字符的版本（如 `v0.2.0-rc1`）标为预发布。手动运行 `release` 只测试、打包和校验，不发布；已有的 Release 不会被覆盖。

发布文件带有 GitHub 构建证明，可用 `gh attestation verify 文件名 --repo JasonL111/ForestCRM` 验证。证明失败会阻止发布。

## 手动检查

以下检查需要真实的显卡和模型，CI 无法覆盖。

### 运行中的模型沙箱

模型处于「就绪」状态时，在终端运行：

```sh
p=$(pgrep -x llama-server | head -1); echo "llama-server pid: $p"
echo "--- 1. TCP/UDP 监听（应为空）"; ss -tulpn 2>/dev/null | grep -i llama
echo "--- 2. 网络命名空间（两行应不同）"; readlink /proc/$p/ns/net /proc/self/ns/net
echo "--- 3. 沙箱里的挂载（不应出现 /home）"; awk '{print $5}' /proc/$p/mountinfo | sort -u | tr '\n' ' '; echo
echo "--- 4. 环境变量（应只有 PATH HOME LANG）"; tr '\0' '\n' < /proc/$p/environ | cut -d= -f1 | tr '\n' ' '; echo
echo "--- 5. socket 目录（应只有 llama.sock）"; ls -la "$XDG_RUNTIME_DIR/forest/run"
```

### 模型文件被篡改

```sh
head -c 1M /dev/urandom > ~/.local/share/forest/models/tamper-test.gguf
```

在「本地模型」页信任这个文件，然后改动一个字节：

```sh
printf x >> ~/.local/share/forest/models/tamper-test.gguf
```

再点「启动」，应显示模型文件和记录的不一致、没有加载。最后删除这个文件。

### 沙箱不可用

停止模型，临时关闭 user namespace（`sudo sysctl user.max_user_namespaces=0`，先记下原值），再点「启动」：页面应写明沙箱建不起来、模型没有启动，笔记照常可以保存。测完恢复原值。

### 助手

用测试库，「关于谁」选一个人，问笔记里没有的信息（比如生日），回答应以「笔记里没有」开头并出现红色标记；问笔记里有的信息，回答应注明出自哪个文件。之后 `~/.local/state/forest/forest.log` 里不应出现人名或问题内容。

## 目录结构

```
bin/forest          启动脚本
scripts/            install-desktop.sh
data/               菜单项模板和图标
packaging/          AppImage 构建：build.sh  Dockerfile  assemble.py  launcher.sh  sources.txt  runtime/  version.py（从 git 标签取版本）
flatpak/            Flatpak 清单、菜单项、metainfo 和启动脚本
src/forest/
├── __main__.py     入口（先关闭核心转储，再启动界面）
├── gui/            主窗口、人物编辑、今天、本地模型页、助手、对话框
├── llm/            模型预设、参数白名单、沙箱、llama-server 进程、客户端、下载、提示词
├── vault/          frontmatter 和正文读写、标准库、加密库、回收站、只读检查工具
├── search/         分词、检索、列表筛选
├── vaultcrypt.py   加密导出和导入（也可以在命令行使用）
├── bundle.py       识别 AppImage 运行环境、选择 llama-server 和 bwrap、菜单项
├── flatpak.py      Flatpak 运行环境
├── reminders.py    提醒用到的日期规则
├── today.py        「今天」页的分组和就地修改
└── settings.py  paths.py  harden.py  safelog.py  uninstall.py
tests/              pytest 测试和虚构的测试库
docs/               设计说明、使用说明、安全设计和本文
```

## 约定

- 界面文字和文档用中文，代码、注释和提交信息用英文。
- 界面文字一律经过 `forest.i18n`：`tr("中文原文", name=值)` 在用到的地方翻译，`trn("{n} 人", n)` 处理英文单复数，模块级常量用 `tr_noop()` 标记、显示时再 `tr()`。中文原文就是键，英文写在 `src/forest/i18n/en.py`。`tests/test_i18n.py` 会检查每条界面文字都有英文、占位符一致、没有漏掉没翻译的中文。写进笔记的内容（段落标题、提示词、日期标记等）是数据，不翻译。
- 不引入需要 pip 安装的运行时依赖；新依赖需要在 openSUSE 官方源里有对应的包。
- 测试只用虚构数据，不要把真实笔记放进仓库、Issue 或日志。

## 速记

文本采集和复核位于 gui/capture_page.py。llm/capture.py 按实际 token 预算拆分身份目录，逐人请求结构化建议。capture.py 逐条验证原文、操作和日期，生成 Change：可安全修复的偏差（空键、只引用半句、改写的观察）就地修复，其余用 Rejected 带原因拒绝，复核页逐条列出，不会让整个人物失败。vault/batch.py 预检版本并在独立文档上应用修改，再统一提交。其他输入方式可复用复核和保存层，目前没有音频采集或音频依赖。

用 `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_capture.py tests/test_gui.py -k capture` 检查模拟响应、界面与写入失败。模拟响应不能衡量模型质量。实机另用虚构资料测试同名、多人饭局、转述、否定、完成承诺和超长上下文，检查归档前后的 Markdown 和今天页。打包检查共用 packaging/check_window.py。
