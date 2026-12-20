"""The 本地模型 pane of the Settings window (settings_window.py): pick and
download a model, start and stop llama-server, and see that it runs in the
sandbox.

All the work happens in ``ModelController``; this page only shows its state
and forwards clicks.  Nothing from the notes is ever sent from here: the
only question this page can ask the model is a fixed test sentence.
"""

from __future__ import annotations

import os
from html import escape

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLineEdit, QProgressBar,
    QPushButton, QRadioButton, QScrollArea, QVBoxLayout, QWidget,
)

from .. import bundle, flatpak
from ..i18n import tr
from ..llm.presets import BACKENDS
from . import pickers
from .dialogs import ChoiceDialog, Disclosure, human_size
from .editor import _Card, _centered, _label, _Segmented
from .llm_control import TEST_PROMPT, ModelController, Status
from .widgets import ChevronCombo, Switch

BACKEND_LABELS = {"ROCm0": "ROCm", "Vulkan0": "Vulkan", "none": "CPU"}
KLIPPER_HINT = "x-kde-passwordManagerHint"
# 上下文长度 choices (token).  0 = the model's own default.  An 8 GB card fits
# the 12B model with 8192, the E4B model with 32768.
CTX_STEPS = (0, 2048, 4096, 8192, 16384, 32768, 65536, 131072)
BUSY_PHASES = ("checking", "verifying", "loading", "stopping")


class CtxCombo(ChevronCombo):
    """上下文长度 as a pop-up button: one item per CTX_STEPS value, so the
    choices can be seen before opening it (HIG Pop-up buttons)."""

    def __init__(self):
        super().__init__()
        for v in CTX_STEPS:
            self.addItem(tr("按模型默认") if v == 0 else tr("{n} token", n=f"{v:,}"), v)

    def value(self) -> int:
        return int(self.currentData())

    def setValue(self, v: int) -> None:
        i = self.findData(v)
        if i < 0:   # a value saved by hand: the nearest step at or below it
            i = max(j for j, s in enumerate(CTX_STEPS) if s <= max(v, 0))
        self.setCurrentIndex(i)


def _button(text: str, primary: bool = False, flat: bool = False) -> QPushButton:
    b = QPushButton(text)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary:
        b.setProperty("primary", True)
    if flat:
        b.setProperty("flat", True)
    return b


def stop_download_dialog(parent, label: str, done: int) -> ChoiceDialog:
    """Stopping a download throws the part already fetched away, so ask
    first (HIG Progress indicators): 继续下载 is the default, Esc keeps
    downloading too."""
    text = (tr("已下载的 {done} 会删掉，下次要从头下载。", done=human_size(done)) if done > 0
            else tr("下次要从头下载。"))
    return ChoiceDialog(parent, tr("停止下载 {label}？", label=label), text,
                        [("stop", tr("停止下载"), "danger"), ("continue", tr("继续下载"), "primary")])


def confirm_stop_download(parent, label: str, done: int) -> bool:
    return stop_download_dialog(parent, label, done).exec_choice() == "stop"


class _ModelRow(QFrame):
    def __init__(self, page: "ModelPage", name: str):
        super().__init__()
        self.setObjectName("ModelRow")
        self.name = name
        self.base_detail = ""      # size and note, without the download status
        self.done = 0              # bytes downloaded so far
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 2, 0, 2)
        h.setSpacing(12)
        self.radio = QRadioButton()
        self.radio.setCursor(Qt.CursorShape.PointingHandCursor)
        v = QVBoxLayout()
        v.setSpacing(1)
        self.title = _label("", "ReminderTitle")
        self.detail = _label("", "ReminderDetail")
        self.detail.setWordWrap(True)
        self.error = _label("", "ReminderDetail")
        self.error.setProperty("tone", "error")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        v.addWidget(self.title)
        v.addWidget(self.detail)
        v.addWidget(self.error)
        self.bar = QProgressBar()
        self.bar.setObjectName("ThinProgress")
        self.bar.setTextVisible(False)
        self.bar.setFixedWidth(120)
        self.bar.setRange(0, 1000)
        self.bar.setAccessibleName(tr("下载进度"))
        self.action = _button("")
        self.delete = _button(tr("删除"), flat=True)
        self.delete.setProperty("danger", True)
        self.delete.setVisible(False)
        h.addWidget(self.radio, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addLayout(v, 1)
        h.addWidget(self.bar, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(self.action, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(self.delete, 0, Qt.AlignmentFlag.AlignVCenter)


class ModelPage(QWidget):
    def __init__(self, ctl: ModelController, parent=None):
        # A pane of the Settings window: the window title and its pane bar
        # already name it, so the page has no title of its own.
        super().__init__(parent)
        self.ctl = ctl
        self.rows: dict[str, _ModelRow] = {}

        self.subtitle = _label(tr("模型只在这台电脑上运行，关在不联网的沙箱里。"), "Subtitle")
        self.subtitle.setWordWrap(True)
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(4, 16, 4, 16)
        hl.addWidget(self.subtitle)

        # ---- status
        self.pill = _label("", "Pill")
        self.pill.setProperty("tone", "overdue")
        self.state = _label("", "StatusTitle")
        self.state.setWordWrap(True)
        self.model_label = _label("", "ReminderDetail")
        self.verify_bar = QProgressBar()
        self.verify_bar.setObjectName("ThinProgress")
        self.verify_bar.setTextVisible(False)
        self.verify_bar.setRange(0, 100)
        self.verify_bar.setAccessibleName(tr("模型进度"))
        self.btn_start = _button(tr("启动"), primary=True)
        self.btn_stop = _button(tr("停止"))
        self.btn_start.clicked.connect(self._start_clicked)
        self.btn_stop.clicked.connect(lambda: self.ctl.stop())
        top = QWidget()
        th = QHBoxLayout(top)
        th.setContentsMargins(0, 6, 0, 6)
        th.setSpacing(12)
        sv = QVBoxLayout()
        sv.setSpacing(2)
        line = QHBoxLayout()
        line.setSpacing(8)
        line.addWidget(self.state, 1)
        line.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)
        sv.addLayout(line)
        sv.addWidget(self.model_label)
        th.addLayout(sv, 1)
        th.addWidget(self.btn_stop, 0, Qt.AlignmentFlag.AlignVCenter)
        th.addWidget(self.btn_start, 0, Qt.AlignmentFlag.AlignVCenter)
        self.hint = _label("", "Hint")
        self.hint.setWordWrap(True)
        self.status_card = _Card()
        self.status_card.add_row(None, top)
        self.bar_row = QWidget()
        br = QHBoxLayout(self.bar_row)
        br.setContentsMargins(18, 0, 18, 6)
        br.addWidget(self.verify_bar)
        self.status_card.lay.addWidget(self.bar_row)
        self.hint_row = QWidget()
        hr = QHBoxLayout(self.hint_row)
        hr.setContentsMargins(18, 0, 18, 8)
        hr.addWidget(self.hint, 1)
        self.btn_log = _button(tr("复制日志"), flat=True)
        self.btn_log.setToolTip(tr("复制 llama-server 最后的输出，方便交给别人看。"
                                   "只在内存里，不写文件；已请求 Klipper 不记录。"))
        self.btn_log.clicked.connect(self.copy_log)
        hr.addWidget(self.btn_log, 0, Qt.AlignmentFlag.AlignTop)
        self.status_card.lay.addWidget(self.hint_row)

        # ---- test sentence (only while the model is ready)
        self.btn_test = _button(tr("试问一句"), flat=True)
        self.btn_test.clicked.connect(self._test_clicked)
        self.test_q = _label(tr("问：{prompt}", prompt=tr(TEST_PROMPT)), "ReminderDetail")
        self.test_a = _label("", "ReminderTitle")
        self.test_a.setWordWrap(True)
        tw = QWidget()
        tv = QVBoxLayout(tw)
        tv.setContentsMargins(0, 6, 0, 6)
        tv.setSpacing(3)
        tl = QHBoxLayout()
        tl.addWidget(self.test_q, 1)
        tl.addWidget(self.btn_test)
        tv.addLayout(tl)
        tv.addWidget(self.test_a)
        self.test_card = _Card()
        self.test_card.add_row(None, tw)

        # ---- models
        self.models_card = _Card()
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.folder = _label("", "Hint")
        self.folder.setWordWrap(True)
        self.folder.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_folder = _button(tr("显示文件夹"), flat=True)
        self.btn_folder.setToolTip(tr("在文件管理器里打开模型文件夹"))
        self.btn_folder.clicked.connect(self.show_folder)
        folder_row = QWidget()
        fr = QHBoxLayout(folder_row)
        fr.setContentsMargins(18, 0, 18, 0)
        fr.setSpacing(8)
        fr.addWidget(self.folder, 1)
        fr.addWidget(self.btn_folder, 0, Qt.AlignmentFlag.AlignTop)

        # ---- advanced options, closed until asked for
        self.advanced = Disclosure(tr("高级选项"))
        self.backend = _Segmented([BACKEND_LABELS[b] for b in BACKENDS])
        self.backend.setMinimumWidth(200)
        self.backend.setToolTip(tr("用哪种方式让显卡算。ROCm 只用于 AMD 显卡，Vulkan 大多数显卡都能用。"
                                   "显卡用不上时会自动改用 CPU。"))
        for b, label in zip(self.backend.buttons, BACKENDS):
            b.setAccessibleName(tr("后端：{name}", name=BACKEND_LABELS[label]))
        self.backend.group.idClicked.connect(self._backend_clicked)
        self.ctx = CtxCombo()
        self.ctx.setMinimumWidth(170)
        self.ctx.setAccessibleName(tr("上下文长度"))   # its row label sits on a holder
        self.ctx.currentIndexChanged.connect(lambda _i: self._ctx_changed(self.ctx.value()))
        self.kv = Switch()
        self.kv.setAccessibleName(tr("省显存"))
        self.kv.toggled.connect(lambda on: self.ctl.set_option(kv_q8=on))
        kv_row = QWidget()
        kh = QHBoxLayout(kv_row)
        kh.setContentsMargins(0, 4, 0, 4)
        kh.setSpacing(10)
        kh.addWidget(self.kv)
        kv_hint = _label(tr("少占显存，回答质量略有下降。"), "ReminderDetail")
        kv_hint.setWordWrap(True)
        kv_hint.setToolTip(tr("KV 缓存用 q8_0。"))
        self.kv.setAccessibleDescription(kv_hint.text())
        kh.addWidget(kv_hint, 1)
        self.server_path = QLineEdit()
        self.server_path.setPlaceholderText("/usr/bin/llama-server")
        self.server_path.setAccessibleName(tr("llama-server 路径"))
        self.server_path.editingFinished.connect(self._path_changed)
        self.btn_choose = _button(tr("选择…"))
        self.btn_choose.clicked.connect(self._choose_server)
        self.path_error = _label("", "Hint")
        self.path_error.setProperty("tone", "error")
        self.path_error.setWordWrap(True)
        self.path_error.setVisible(False)
        # All-in-one bundle: its own llama-server (Vulkan), or one given by path
        # (for example the system's ROCm build from the llamacpp package).
        self.server_kind = _Segmented([tr("内置"), tr("指定路径")])
        self.server_kind.setMinimumWidth(200)
        self.server_kind.group.idClicked.connect(self._server_kind_clicked)
        self.server_note = _label("", "ReminderDetail")
        self.server_note.setWordWrap(True)
        server_box = QWidget()
        sb = QVBoxLayout(server_box)
        sb.setContentsMargins(0, 4, 0, 4)
        sb.setSpacing(8)
        path_line = QHBoxLayout()
        path_line.setSpacing(8)
        path_line.addWidget(self.server_path, 1)
        path_line.addWidget(self.btn_choose)
        sb.addLayout(path_line)
        sb.addWidget(self.path_error)
        sb.addWidget(self.server_note)
        bundled = self.ctl.is_bundle()
        self.server_kind.setVisible(bundled)
        self.server_note.setVisible(bundled)
        self.options_card = _Card()
        self.options_card.add_row(tr("后端"), _left(self.backend))
        self.options_card.add_row(tr("上下文长度"), _left(self.ctx))
        self.options_card.add_row(tr("省显存"), kv_row)
        if flatpak.inside():  # one llama-server, no choice: only the note
            self.options_card.add_row(tr("程序"), server_box)
            self.options_hint = _label(tr("改动在下次启动时生效。模型只在隔离环境里运行，"
                                       "隔离环境建不起来就不启动。"), "Hint")
        elif bundled:        # 程序: 内置 | 指定路径, then the path and a note under it
            self.options_card.add_row(tr("程序"), _left(self.server_kind))
            self.options_card.add_row("", server_box)
            self.options_hint = _label(tr("改动在下次启动时生效。模型只在沙箱里运行，沙箱建不起来就不启动。"), "Hint")
        else:
            self.options_card.add_row(tr("程序"), server_box)
            self.options_hint = _label(tr("改动在下次启动时生效。模型只在沙箱里运行，沙箱建不起来就不启动。"), "Hint")
        self.options_hint.setWordWrap(True)
        self.options_box = QWidget()
        ob = QVBoxLayout(self.options_box)
        ob.setContentsMargins(0, 0, 0, 0)
        ob.setSpacing(12)
        ob.addWidget(self.options_card)
        ob.addWidget(_indent(self.options_hint))
        self.options_box.setVisible(False)
        self.advanced.toggled.connect(self.options_box.setVisible)

        col = QWidget()
        cl = QVBoxLayout(col)
        cl.setContentsMargins(0, 0, 0, 28)
        cl.setSpacing(12)
        cl.addWidget(self.status_card)
        cl.addWidget(self.test_card)
        cl.addSpacing(6)
        cl.addWidget(_section(tr("模型")))
        cl.addWidget(self.models_card)
        cl.addWidget(folder_row)
        cl.addSpacing(6)
        cl.addWidget(self.advanced, 0, Qt.AlignmentFlag.AlignLeft)
        cl.addWidget(self.options_box)
        holder = QWidget()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(0, 0, 0, 0)
        hv.setSpacing(0)
        hv.addWidget(_centered(head))
        hv.addWidget(_centered(col))
        hv.addStretch(1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        # Not a Tab stop of its own; it still scrolls to the focused control.
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setWidget(holder)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.scroll)

        ctl.status_changed.connect(self.show_status)
        ctl.models_changed.connect(self.refresh_models)
        ctl.download_progress.connect(self._on_download_progress)
        ctl.download_finished.connect(self._on_download_finished)
        ctl.trust_finished.connect(self._on_trust_finished)
        ctl.test_piece.connect(lambda p: self.test_a.setText(self.test_a.text() + p))
        ctl.test_finished.connect(self._on_test_finished)
        self.load_options()
        self.refresh_models()
        self.show_status(ctl.status)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # Files put into the folder while the page was away show up now,
        # also where the folder can't be watched.
        self.ctl.check_folder()

    # ---------------------------------------------------------------- state
    def start_blocker(self) -> str:
        """Why 启动 can't work yet, said before the click; "" when it can."""
        m = self.ctl.current_model()
        if self.ctl.downloading(m.name):
            return tr("{label} 下载完就能启动。", label=m.label)
        if not m.present:
            return tr("先下载 {label}，或在下面选一个已下载的模型。", label=m.label)
        if m.expected is None:
            return tr("先信任 {label}：点它旁边的「信任…」。", label=m.label)
        return ""

    def show_status(self, st: Status) -> None:
        percent = max(st.progress, 0)
        self.state.setText(f"{st.text} {percent}%" if st.phase == "verifying" else st.text)
        # Words carry the state; the pill only marks an error, in red.
        error = st.phase in ("exited", "failed")
        self.pill.setText(tr("出错") if error else "")
        self.pill.setVisible(error)
        m = self.ctl.current_model()
        detail = m.label
        if self.ctl.running() or st.phase == "stopping":
            detail += tr(" · {backend} · 沙箱里", backend=BACKEND_LABELS.get(self.ctl.server.backend, self.ctl.server.backend))
        self.model_label.setText(detail)
        # Something is going on: keep a bar moving, measured only while checking the file.
        self.bar_row.setVisible(st.phase in BUSY_PHASES)
        if st.phase == "verifying":
            self.verify_bar.setRange(0, 100)
            self.verify_bar.setValue(percent)
        else:
            self.verify_bar.setRange(0, 0)
        self.verify_bar.setAccessibleDescription(self.state.text())
        busy = self.ctl.busy()
        running = self.ctl.running()
        blocker = "" if busy or running else self.start_blocker()
        hint = st.hint or blocker
        self.hint.setText(hint)
        self.btn_log.setVisible((st.phase in ("exited", "failed") or bool(self.ctl.cpu_reason))
                                and self.ctl.has_log())
        self.btn_log.setText(tr("复制日志"))
        self.hint_row.setVisible(bool(hint) or self.btn_log.isVisibleTo(self.hint_row))
        self.btn_start.setText(tr("重新启动模型") if st.phase == "exited" else tr("启动"))
        self.btn_start.setEnabled(not busy and not running and not blocker)
        self.btn_start.setToolTip(blocker)
        self.btn_stop.setEnabled(running or st.phase in ("checking", "verifying"))
        self.btn_stop.setText(tr("取消") if st.phase == "verifying" else tr("停止"))
        ready = st.phase == "ready"
        self.btn_test.setEnabled(ready)
        self.test_card.setVisible(ready)
        if not ready:
            self.test_a.setText("")
        locked = busy or running
        for row in self.rows.values():
            row.radio.setEnabled(not locked)
            row.radio.setToolTip(tr("停止模型后才能换。") if locked else "")
            row.delete.setEnabled(not busy)

    def load_options(self) -> None:
        s = self.ctl.settings
        choice = self.ctl.server_choice()
        backend = self.ctl.effective_backend()
        self.backend.buttons[BACKENDS.index(backend) if backend in BACKENDS else 0].setChecked(True)
        for b, button in zip(BACKENDS, self.backend.buttons):
            button.setEnabled(not choice.builtin or b in bundle.BUILTIN_BACKENDS)
        self.ctx.blockSignals(True)
        self.ctx.setValue(s.ctx)
        self.ctx.blockSignals(False)
        self.kv.blockSignals(True)
        self.kv.setChecked(s.kv_q8)
        self.kv.blockSignals(False)
        self.server_path.setText("" if s.server_path == bundle.BUILTIN else s.server_path)
        self._show_path_error("")
        if flatpak.inside():
            self.server_kind.setVisible(False)
            self.server_path.setVisible(False)
            self.btn_choose.setVisible(False)
            self.server_note.setText(tr("用 Flatpak 自带的 llama-server，只有 Vulkan。"
                                     "它在 Flatpak 另开的隔离环境里运行：不能联网，看不到你的文件，只能读模型文件。"))
        elif self.ctl.is_bundle():
            by_path = s.server_path != bundle.BUILTIN
            self.server_kind.buttons[1 if by_path else 0].setChecked(True)
            self.server_path.setVisible(by_path)
            self.btn_choose.setVisible(by_path)
            if choice.builtin and s.server_path != bundle.BUILTIN:
                note = (tr("{server_path} 不存在，先用内置的。内置的 llama-server 只有 Vulkan；要用 ROCm，装上系统的 llamacpp 后选「指定路径」。", server_path=s.server_path))
            elif choice.builtin:
                note = (tr("用 Forest 自带的 llama-server，只有 Vulkan。要用 ROCm，装上系统的 llamacpp "
                        "（sudo zypper install llamacpp）后选「指定路径」，填 /usr/bin/llama-server。"))
            else:
                note = tr("用这个路径上的 llama-server，后端 ROCm 和 Vulkan 都能选（看它支持哪个）。")
            self.server_note.setText(note)

    def refresh_models(self) -> None:
        # The rows are built again; keep the keyboard where it was.
        keep = self._focused_row_part()
        _clear_layout(self.models_card.lay)
        self.models_card._rows = 0
        for b in self.group.buttons():
            self.group.removeButton(b)
        self.rows.clear()
        current = self.ctl.current_model().name
        for m in self.ctl.store.list():
            self._add_model_row(m, current)
            voice = self.ctl.store.voice(m)
            # The voice part sits under its model, once there is a model to
            # load it with (or it is already there).
            if voice is not None and (m.present or voice.present or self.ctl.downloading(voice.name)):
                self._add_voice_row(voice)
        self.folder.setText(tr("模型文件夹：{dir}。自己的 .gguf 文件放进去即可。", dir=self.ctl.store.dir))
        self._tab_order()
        self.show_status(self.ctl.status)
        self._restore_focus(keep)

    def _tab_order(self) -> None:
        """Tab follows the page from top to bottom, also after the rows are rebuilt."""
        chain: list[QWidget] = [self.btn_stop, self.btn_start, self.btn_log, self.btn_test]
        for row in self.rows.values():
            chain += [row.radio, row.action, row.delete]
        chain += [self.btn_folder, self.advanced, *self.backend.buttons, self.ctx, self.kv,
                  *self.server_kind.buttons, self.server_path, self.btn_choose]
        # Parts that are not on this page (程序 outside a bundle) stay out.
        chain = [w for w in chain if w.window() is self.window()]
        for a, b in zip(chain, chain[1:]):
            QWidget.setTabOrder(a, b)

    def _focused_row_part(self) -> tuple[str, str] | None:
        w = QGuiApplication.focusObject()
        for name, row in self.rows.items():
            for part in ("radio", "action", "delete"):
                if getattr(row, part) is w:
                    return name, part
        return None

    def _restore_focus(self, keep: tuple[str, str] | None) -> None:
        if keep is None or keep[0] not in self.rows:
            return
        w = getattr(self.rows[keep[0]], keep[1])
        if not w.isVisibleTo(self) or not w.isEnabled():
            w = self.rows[keep[0]].radio
        w.setFocus(Qt.FocusReason.OtherFocusReason)

    def _add_voice_row(self, v) -> None:
        """One indented row for a model's voice part: no radio button (it is
        not a model to choose), only 下载, 取消 or 删除."""
        row = _ModelRow(self, v.name)
        policy = row.radio.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        row.radio.setSizePolicy(policy)
        row.radio.hide()
        row.title.setText(tr("语音组件"))
        parts = [tr("速记页的「听写」要用"), human_size(v.voice.size)]
        row.base_detail = " · ".join(parts)
        downloading = self.ctl.downloading(v.name)
        if downloading:
            parts.append(tr("正在下载"))
        elif not v.present:
            parts.append(tr("未下载"))
        else:
            parts.append(tr("已下载"))
        row.detail.setText(" · ".join(parts))
        error = self.ctl.errors.get(v.name, "")
        row.error.setText(error)
        row.error.setVisible(bool(error))
        row.bar.setVisible(downloading)
        if downloading:
            row.action.setText(tr("取消"))
            row.action.setAccessibleName(f"{tr('取消')} {v.label}")
            row.action.clicked.connect(lambda _=False, n=v.name: self._cancel_download(n))
        elif not v.present:
            row.action.setText(tr("重试") if error else tr("下载"))
            row.action.setAccessibleName(tr("下载 {label} 的语音组件", label=v.voice.label))
            row.action.clicked.connect(lambda _=False, n=v.name: self.ctl.download(n))
        else:
            row.action.setVisible(False)
            row.delete.setVisible(True)
            row.delete.setAccessibleName(tr("删除 {label} 的语音组件", label=v.voice.label))
            row.delete.setToolTip("<qt>" + escape(tr("从模型文件夹删掉 {name}，腾出 {size}", name=v.name, size=human_size(v.size or 0))) + "</qt>")
            row.delete.clicked.connect(lambda _=False, n=v.name: self.ctl.delete_model(n))
        self.rows[v.name] = row
        self.models_card.add_row(None, row, inset=18 + 28)

    def _add_model_row(self, m, current: str) -> None:
        row = _ModelRow(self, m.name)
        row.title.setText(m.label)
        parts = []
        if m.preset:
            parts.append(tr(m.preset.note))
            parts.append(human_size(m.preset.size))
        elif m.size is not None:
            parts.append(human_size(m.size))
        row.base_detail = " · ".join(parts)
        downloading = self.ctl.downloading(m.name)
        if downloading:
            parts.append(tr("正在下载"))
        elif not m.present:
            parts.append(tr("未下载"))
        elif m.expected is None:
            parts.append(tr("尚未信任"))
        else:
            parts.append(tr("已下载"))
        row.detail.setText(" · ".join(parts))
        error = self.ctl.errors.get(m.name, "")
        row.error.setText(error)
        row.error.setVisible(bool(error))
        row.radio.setChecked(m.name == current)
        row.radio.setAccessibleName(m.label)
        row.radio.setAccessibleDescription(" · ".join(x for x in (row.detail.text(), error) if x))
        row.radio.toggled.connect(lambda on, n=m.name: on and self.ctl.choose(n))
        self.group.addButton(row.radio)
        row.bar.setVisible(downloading)
        if downloading:
            row.action.setText(tr("取消"))
            row.action.clicked.connect(lambda _=False, n=m.name: self._cancel_download(n))
        elif m.preset and not m.present:
            row.action.setText(tr("重试") if error else tr("下载"))
            row.action.clicked.connect(lambda _=False, n=m.name: self.ctl.download(n))
        elif not m.preset and m.expected is None:
            row.action.setText(tr("信任…"))
            row.action.clicked.connect(lambda _=False, n=m.name: self.ctl.trust(n))
        else:
            row.action.setVisible(False)
        if row.action.text():
            row.action.setAccessibleName(f"{row.action.text()} {m.label}")
        if m.present and not downloading:
            row.delete.setVisible(True)
            row.delete.setAccessibleName(tr("删除 {label}", label=m.label))
            row.delete.setToolTip("<qt>" + escape(tr("从模型文件夹删掉 {name}，腾出 {size}", name=m.name, size=human_size(m.size or 0))) + "</qt>")
            row.delete.clicked.connect(lambda _=False, n=m.name: self.ctl.delete_model(n))
        self.rows[m.name] = row
        self.models_card.add_row(None, row, inset=18 + 28)

    # --------------------------------------------------------------- events
    def _start_clicked(self) -> None:
        if self.ctl.status.phase == "exited":
            self.ctl.restart()
        else:
            self.ctl.start()

    def _test_clicked(self) -> None:
        self.test_a.setText("")
        self.btn_test.setEnabled(False)
        self.ctl.test_line()

    def _on_test_finished(self, err: str) -> None:
        if err:
            self.test_a.setText(err)
        self.btn_test.setEnabled(self.ctl.status.phase == "ready")

    def copy_log(self) -> None:
        data = QMimeData()
        data.setText(self.ctl.log_text())
        data.setData(KLIPPER_HINT, b"secret")
        QGuiApplication.clipboard().setMimeData(data)
        self.btn_log.setText(tr("已复制"))

    def show_folder(self) -> bool:
        """Open the models folder in the file manager (only that, on this
        computer); made first, so there is a place to put files."""
        d = self.ctl.store.dir
        try:
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            return False
        self.ctl.check_folder()
        return QDesktopServices.openUrl(QUrl.fromLocalFile(str(d)))

    def _cancel_download(self, name: str) -> None:
        row = self.rows.get(name)
        m = self.ctl.store.get(name)
        if confirm_stop_download(self, m.label, row.done if row else 0):
            self.ctl.cancel_download(name)

    def _ctx_changed(self, v: int) -> None:
        if v and v < 1024:
            v = 1024
        self.ctl.set_option(ctx=v)

    def _show_path_error(self, text: str) -> None:
        self.path_error.setText(text)
        self.path_error.setVisible(bool(text))
        self.server_path.setProperty("invalid", bool(text))
        self.server_path.setAccessibleDescription(text)
        self.server_path.style().unpolish(self.server_path)
        self.server_path.style().polish(self.server_path)

    def _path_changed(self) -> None:
        """Check the path where it was typed; keep what was typed and say
        what is wrong next to it (HIG Writing), instead of putting the old
        value back."""
        if flatpak.inside():
            return
        p = self.server_path.text().strip()
        cur = self.ctl.settings.server_path
        if not p:                            # cleared: back to what is in use
            self.server_path.setText("" if cur == bundle.BUILTIN else cur)
            self._show_path_error("")
            return
        if not (p.startswith("/") and p.endswith("llama-server")):
            self._show_path_error(tr("填 llama-server 的完整路径，例如 /usr/bin/llama-server。"))
            return
        if not (os.path.isfile(p) and os.access(p, os.X_OK)):
            self._show_path_error(tr("这个文件不存在或不能运行。"))
            return
        self._show_path_error("")
        if p != cur:
            self.ctl.set_option(server_path=p)
            self.load_options()

    def _choose_server(self) -> None:
        start = os.path.dirname(self.server_path.text().strip()) or "/usr/bin"
        path = pickers.open_file(self, tr("选择 llama-server"), start, tr("所有文件 (*)"))
        if path:
            self.server_path.setText(path)
            self._path_changed()

    def _server_kind_clicked(self, i: int) -> None:
        if i == 0:
            self.ctl.set_option(server_path=bundle.BUILTIN)
        else:
            self.ctl.set_option(server_path="/usr/bin/llama-server")
        self.load_options()

    def _backend_clicked(self, i: int) -> None:
        self.ctl.set_option(backend=BACKENDS[i])

    def _on_download_progress(self, name: str, done: int, total: int) -> None:
        row = self.rows.get(name)
        if not row:
            return
        if total <= 0:                       # the server or caller gave no size
            m = self.ctl.store.get(name)
            total = m.preset.size if m and m.preset else (m.voice.size if m and m.voice else 0)
        value = permille(done, total)
        if value is None:
            row.bar.setRange(0, 0)           # size unknown: busy bar
        else:
            row.bar.setRange(0, 1000)
            row.bar.setValue(value)
        row.done = max(done, 0)
        of = f" / {human_size(total)}" if total > 0 else ""
        row.detail.setText(tr("{status} · 正在下载 {done}{of}", status=row.base_detail, done=human_size(row.done), of=of))
        row.bar.setAccessibleDescription(f"{human_size(row.done)}{of}")

    def _away(self) -> bool:
        return not self.window().isVisible()

    def _on_download_finished(self, name: str, err: str) -> None:
        # The row says what went wrong (models_changed rebuilds it); an
        # alert only when the page is not there to show it, over the
        # window that is (this page's own window is closed then).
        if err and err != tr("已取消") and self._away():
            m = self.ctl.store.get(name)
            self.ctl.prompter.info(self.ctl.parent_widget(), tr("没能下载 {label}", label=m.label),
                                   self.ctl.errors.get(name, err))

    def _on_trust_finished(self, name: str, err: str) -> None:
        if err and self._away():
            self.ctl.prompter.info(self.ctl.parent_widget(), tr("没能信任这个模型"), err)


def permille(done: int, total: int) -> int | None:
    """Download progress as 0..1000 for the bar, or None when the size is unknown."""
    if total <= 0:
        return None
    return max(0, min(1000, done * 1000 // total))


def _section(text: str) -> QWidget:
    heading = _label(text, "CardTitle")
    heading.setContentsMargins(4, 0, 4, 0)
    return heading


def _indent(w: QWidget) -> QWidget:
    holder = QWidget()
    h = QHBoxLayout(holder)
    h.setContentsMargins(18, 0, 18, 0)
    h.addWidget(w)
    return holder


def _left(w: QWidget) -> QWidget:
    holder = QWidget()
    h = QHBoxLayout(holder)
    h.setContentsMargins(0, 0, 0, 0)
    h.addWidget(w)
    h.addStretch(1)
    return holder


def _clear_layout(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())
            item.layout().deleteLater()
