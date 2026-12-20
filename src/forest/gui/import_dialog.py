"""The preview shown before contacts from a .vcf or CSV file are written.

One row per contact: what will happen to it (new note, skip, merge into an
existing person), its name, a phone or email to recognise it by, the file
name a new note gets, and why a row looks like a duplicate.  Nothing is
written here; the window does that after 导入.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView, QProgressBar,
    QStyledItemDelegate, QTableWidget, QTableWidgetItem,
)

from .. import contacts_import as ci
from ..i18n import tr, trn
from ..vault.frontmatter import FrontmatterError
from ..vault.library import LibraryError
from ..vault.naming import is_valid_stem
from .dialogs import _label, _Shell
from .labels import field_label
from .widgets import ChevronCombo

COL_ACTION, COL_NAME, COL_DETAIL, COL_STEM, COL_NOTE = range(5)
COMBO_PAD = 48            # the theme's padding, margins and drawn chevron around the text
# The most the text columns take, each sized to its content up to this; in a
# narrower window they shrink together so 说明, which says why a row looks like
# a duplicate, stays readable.
COLUMN_WIDTHS = {COL_NAME: 180, COL_DETAIL: 170, COL_STEM: 140}
NOTE_MIN = 240
MIN_SCALE = 0.6


def _reason(why: str) -> str:
    return {"name": tr("姓名相同"), "phone": tr("手机号相同"), "email": tr("邮箱相同")}.get(why, "")


def summary_lines(result: ci.ParseResult, entries: list[ci.Entry], file_name: str) -> list[str]:
    """What the dialog says above the table, one sentence each."""
    dups = sum(1 for e in entries if e.match or e.earlier >= 0)
    lines = [trn("从「{file}」读到 {n} 人。点「导入」之前不会写入任何文件。", len(entries), file=file_name)]
    if dups:
        lines.append(trn("{n} 人可能已经在库里或在文件里重复，默认跳过；也可以合并，"
                         "合并只补上空着的资料，不改已有的。", dups))
    if result.custom_keys:
        lines.append(tr("认不出的列存为自定义资料：{keys}。",
                        keys=tr("、").join(field_label(k) for k in result.custom_keys[:8])
                        + (tr("等") if len(result.custom_keys) > 8 else "")))
    if result.photo_links:
        lines.append(trn("{n} 张照片是网络链接，没有下载。", result.photo_links))
    if result.without_name:
        lines.append(trn("{n} 条没有姓名、邮箱或电话，已略过。", result.without_name))
    if result.truncated:
        lines.append(tr("文件里超过 {n} 人，只读了前 {n} 人。", n=ci.MAX_CONTACTS))
    return lines


class _ElideEnd(QStyledItemDelegate):
    """Names and sentences keep their start when cut short; the table
    itself cuts in the middle, so addresses and file names keep both ends."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        option.textElideMode = Qt.TextElideMode.ElideRight


class _RowFocus(QObject):
    """Selects a row when the combo in it gets keyboard focus, so the row
    being changed is visible (HIG Focus and selection)."""

    def __init__(self, dialog: "ImportDialog"):
        super().__init__(dialog)
        self.dialog = dialog

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.FocusIn and obj in self.dialog.combos:
            row = self.dialog.combos.index(obj)
            self.dialog.table.selectRow(row)
            self.dialog.table.scrollToItem(self.dialog.table.item(row, COL_NAME))
        return False


class ImportDialog(_Shell):
    """``entries`` are changed in place: each one's action and file name."""

    def __init__(self, parent, result: ci.ParseResult, entries: list[ci.Entry], file_name: str,
                 names: dict[str, str], exists):
        super().__init__(parent, tr("导入联系人"), "\n".join(summary_lines(result, entries, file_name)),
                         width=680)
        self.resize(980, 580)
        self.entries = entries
        self._exists = exists
        self.combos: list[ChevronCombo] = []
        self._row_focus = _RowFocus(self)

        has_dups = any(e.match for e in entries)
        if has_dups:
            row = QHBoxLayout()
            label = _label(tr("库里已有的人："), "DialogText")
            label.setWordWrap(False)
            row.addWidget(label)
            self.bulk = ChevronCombo(self)
            self.bulk.setObjectName("ImportBulk")
            self.bulk.setAccessibleName(tr("库里已有的人"))
            self.bulk.addItem(tr("全部跳过"), ci.SKIP)
            self.bulk.addItem(tr("全部合并"), ci.MERGE)
            self.bulk.currentIndexChanged.connect(self._bulk_changed)
            label.setBuddy(self.bulk)
            row.addWidget(self.bulk)
            row.addStretch(1)
            self.body.addLayout(row)
        else:
            self.bulk = None

        t = self.table = QTableWidget(len(entries), 5, self)
        t.setObjectName("ImportTable")
        t.setAccessibleName(tr("要导入的联系人"))
        t.setHorizontalHeaderLabels([tr("方式"), tr("姓名"), tr("联系方式"), tr("文件名"), tr("说明")])
        t.verticalHeader().setVisible(False)
        t.setShowGrid(False)
        t.setWordWrap(False)
        # File names and addresses keep both ends when a column is narrow.
        t.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._elide_end = _ElideEnd(t)
        for col in (COL_NAME, COL_NOTE):
            t.setItemDelegateForColumn(col, self._elide_end)
        t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        # Tab moves between the dialog's controls; arrows move within the table.
        t.setTabKeyNavigation(False)
        t.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                          | QAbstractItemView.EditTrigger.EditKeyPressed
                          | QAbstractItemView.EditTrigger.SelectedClicked)
        h = t.horizontalHeader()
        for col in (COL_ACTION, COL_NAME, COL_DETAIL, COL_STEM):
            h.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        h.setStretchLastSection(True)
        h.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for i, e in enumerate(entries):
            self._fill_row(i, e, names)
        # Every row's combo is as wide as the longest label any of them can show,
        # so the column lines up and leaves the rest of the width to the text.
        combo_width = max((self._combo_width(c) for c in self.combos), default=120)
        for c in self.combos:
            c.setMinimumWidth(combo_width)
        t.setColumnWidth(COL_ACTION, combo_width + 10)
        self.preferred_widths: dict[int, int] = {}
        self._auto_columns, self._sizing = True, False
        self._fit_columns()
        h.sectionResized.connect(self._column_resized)
        t.viewport().installEventFilter(self)
        t.itemChanged.connect(self._stem_edited)
        self.body.addWidget(t, 1)

        self.error = _label("", "DialogError")
        self.error.setProperty("tone", "error")
        self.error.setVisible(False)
        self.body.addWidget(self.error)
        self.add_button(tr("取消"), self.reject)
        self.ok_button = self.add_button(tr("导入"), self._try_accept, primary=True)
        self._update_count()

    def _measure_columns(self) -> None:
        """Short names and numbers leave their spare room to 说明.  A skipped
        row's file name counts too: it shows once the row is set to 新建."""
        t, h = self.table, self.table.horizontalHeader()
        t.ensurePolished()
        h.ensurePolished()
        fm = t.fontMetrics()
        stems = max((fm.horizontalAdvance(e.stem) for e in self.entries), default=0)
        for col, cap in COLUMN_WIDTHS.items():
            content = t.sizeHintForColumn(col) if col != COL_STEM else stems
            self.preferred_widths[col] = min(cap, max(content, h.sectionSizeHint(col)) + 16)

    def _fit_columns(self) -> None:
        if not self._auto_columns:
            return
        if not self.preferred_widths:
            self._measure_columns()
        room = self.table.viewport().width() - self.table.columnWidth(COL_ACTION) - NOTE_MIN
        scale = min(1.0, max(MIN_SCALE, room / sum(self.preferred_widths.values())))
        self._sizing = True
        for col, width in self.preferred_widths.items():
            self.table.setColumnWidth(col, int(width * scale))
        self._sizing = False

    def _column_resized(self, col: int, _old: int, _new: int) -> None:
        """Once people size a column themselves, their widths stay."""
        if not self._sizing and col in COLUMN_WIDTHS:
            self._auto_columns = False

    def eventFilter(self, obj, event) -> bool:
        if obj is self.table.viewport() and event.type() == QEvent.Type.Resize:
            self._fit_columns()
        return super().eventFilter(obj, event)

    @staticmethod
    def _combo_width(combo: ChevronCombo) -> int:
        fm = combo.fontMetrics()
        return max(fm.horizontalAdvance(combo.itemText(k)) for k in range(combo.count())) + COMBO_PAD

    # ---------------------------------------------------------------- rows
    def _fill_row(self, i: int, e: ci.Entry, names: dict[str, str]) -> None:
        c = e.contact
        combo = ChevronCombo(self.table)
        combo.setAccessibleName(tr("{name} 的导入方式", name=c.name))
        if e.match:
            combo.addItem(tr("跳过"), ci.SKIP)
            combo.addItem(tr("合并"), ci.MERGE)        # the 说明 column names the person
            combo.addItem(tr("仍然新建"), ci.CREATE)
            note = tr("可能是「{name}」（{why}）", name=names.get(e.match, e.match), why=_reason(e.reason))
        elif e.earlier >= 0:
            combo.addItem(tr("跳过"), ci.SKIP)
            combo.addItem(tr("仍然新建"), ci.CREATE)
            note = tr("和前面的「{name}」重复（{why}）",
                      name=self.entries[e.earlier].contact.name, why=_reason(e.reason))
        else:
            combo.addItem(tr("新建"), ci.CREATE)
            combo.addItem(tr("跳过"), ci.SKIP)
            extras = []
            if c.photo:
                extras.append(tr("有头像"))
            n = len(c.fields)
            if n:
                extras.append(trn("另有 {n} 项资料", n))
            note = tr("、").join(extras)
        combo.setCurrentIndex(max(combo.findData(e.action), 0))
        combo.setAccessibleDescription(note)
        combo.currentIndexChanged.connect(lambda _i, row=i: self._action_changed(row))
        combo.installEventFilter(self._row_focus)
        self.combos.append(combo)
        self.table.setCellWidget(i, COL_ACTION, combo)
        for col, text in ((COL_NAME, c.name),
                          (COL_DETAIL, (c.phones or c.emails or [""])[0]),
                          (COL_STEM, e.stem), (COL_NOTE, note)):
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(i, col, item)
        self._show_stem(i)

    def _show_stem(self, i: int) -> None:
        """A file name only means something for a new note."""
        item = self.table.item(i, COL_STEM)
        if item is None:
            return
        creating = self.entries[i].action == ci.CREATE
        self.table.blockSignals(True)
        item.setText(self.entries[i].stem if creating else "")
        item.setToolTip(tr("{stem}\n双击或按 F2 修改文件名", stem=self.entries[i].stem) if creating else "")
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if creating:
            flags |= Qt.ItemFlag.ItemIsEditable
        item.setFlags(flags)
        self.table.blockSignals(False)

    def _action_changed(self, row: int) -> None:
        self.entries[row].action = self.combos[row].currentData()
        self._show_stem(row)
        self._update_count()
        self._recheck()

    def _bulk_changed(self, _index: int) -> None:
        action = self.bulk.currentData()
        for i, e in enumerate(self.entries):
            if e.match:
                self.combos[i].setCurrentIndex(self.combos[i].findData(action))

    def _stem_edited(self, item: QTableWidgetItem) -> None:
        if item.column() == COL_STEM and self.entries[item.row()].action == ci.CREATE:
            self.entries[item.row()].stem = item.text().strip()
            self._show_stem(item.row())
            self._recheck()

    def _update_count(self) -> None:
        n = sum(1 for e in self.entries if e.action in (ci.CREATE, ci.MERGE))
        self.ok_button.setText(trn("导入 {n} 人", n) if n else tr("导入"))
        self.ok_button.setEnabled(n > 0)

    # ------------------------------------------------------------- accept
    def _recheck(self) -> None:
        """Once an error shows, keep it current while the names are fixed."""
        if self.error.isVisible():
            msg = find_stem_problem(self.entries, self._exists)[1]
            self.error.setText(msg)
            self.error.setVisible(bool(msg))

    def _try_accept(self) -> None:
        row, msg = find_stem_problem(self.entries, self._exists)
        if not msg:
            self.accept()
            return
        self.error.setText(msg)
        self.error.setVisible(True)
        # Show the problem where it is: select the row and open its file name.
        item = self.table.item(row, COL_STEM)
        self.table.scrollToItem(item)
        self.table.setCurrentCell(row, COL_STEM)
        self.table.setFocus(Qt.FocusReason.OtherFocusReason)
        self.table.editItem(item)


def find_stem_problem(entries: list[ci.Entry], exists) -> tuple[int, str]:
    """The first row whose new file name won't do, and what is wrong with
    it; ``(-1, "")`` when every new note can be written."""
    creating = [e.stem for e in entries if e.action == ci.CREATE]
    seen: set[str] = set()
    for row, e in enumerate(entries):
        if e.action != ci.CREATE:
            continue
        if not is_valid_stem(e.stem):
            suggestion = ci.stem_for(e.contact, lambda s: s in seen or s in creating or exists(s))
            return row, tr("「{name}」的文件名只能用小写字母、数字和连字符，比如 {suggestion}",
                           name=e.contact.name, suggestion=suggestion)
        if e.stem in seen or exists(e.stem):
            return row, tr("文件名「{stem}」已经有人用了", stem=e.stem)
        seen.add(e.stem)
    return -1, ""


def check_stems(entries: list[ci.Entry], exists) -> str:
    """What is wrong with the file names of the new notes, or ""."""
    return find_stem_problem(entries, exists)[1]


# ------------------------------------------------------------------ writing

IMPORT_MAX_PIXELS = 16_000_000


def avatar_from_photo(photo: bytes) -> bytes | None:
    """The stored avatar for an embedded contact photo: decoded with the
    decoder its first bytes name (JPEG, PNG or WebP only), the centre square
    redrawn at 256 px and written as a fresh JPEG without metadata."""
    from . import avatars
    image = avatars.decode(photo, IMPORT_MAX_PIXELS, auto_transform=True)
    if image is None:
        return None
    return avatars.encode(avatars.render(image, avatars.default_square(image)))


@dataclass
class Outcome:
    created: list[str] = field(default_factory=list)      # stems
    merged: list[str] = field(default_factory=list)       # stems
    skipped: int = 0
    failed: list[str] = field(default_factory=list)       # contact names
    kept: int = 0             # existing values left as they were
    photos: int = 0
    stopped: bool = False     # the person stopped the import part way
    left: int = 0             # contacts not written because of that


def _write_one(library, e: ci.Entry, out: Outcome) -> None:
    """Create or merge one contact.  The note is written atomically, then
    its photo; nothing is left half written if the import stops after it."""
    c = e.contact
    if e.action == ci.SKIP:
        out.skipped += 1
        return
    try:
        if e.action == ci.CREATE:
            library.create_person(e.stem, c.name, ci.new_fields(c))
            out.created.append(e.stem)
            stem = e.stem
        elif e.action == ci.MERGE and e.match:
            person = library.load(library.people_dir / f"{e.match}.md")
            if person.read_only_reason:
                out.failed.append(c.name)
                return
            r = ci.merge(person, c)
            library.save(person)
            out.merged.append(e.match)
            out.kept += len(r.kept) + len(r.locked)
            stem = e.match
        else:
            out.skipped += 1
            return
    except (OSError, ValueError, TypeError, LibraryError, FrontmatterError):
        out.failed.append(c.name)
        return
    if c.photo:
        try:
            if library.read_avatar(stem) is None and (data := avatar_from_photo(c.photo)):
                library.set_avatar(stem, data)
                out.photos += 1
        except (OSError, ValueError):
            pass


def write(library, entries: list[ci.Entry]) -> Outcome:
    """Create and merge as the entries say.  Each note is written on its
    own (atomically); one that fails is reported and the rest go on."""
    out = Outcome()
    for e in entries:
        _write_one(library, e, out)
    return out


# Below this many notes the write takes about a second and a busy cursor is enough.
PROGRESS_FROM = 50
TICK_SECONDS = 0.03       # work per turn of the event loop, so the window stays responsive
PAUSED_POLL_MS = 250      # how often to look again while the library is locked


class WriteProgressDialog(_Shell):
    """A determinate bar while the notes are written, with 停止.  Writing
    happens between turns of the event loop on the GUI thread, so when 停止
    is handled no note is half written; the ones already written stay."""

    def __init__(self, parent, total: int):
        super().__init__(parent, tr("正在导入联系人"),
                         tr("每个人写完就存好。停止后，已经写入的人留在库里，其余的不导入。"), width=440)
        self.total = total
        self.stop_requested = False
        self.status = _label("", "ImportStatus")
        self.status.setWordWrap(False)
        self.body.addWidget(self.status)
        self.bar = QProgressBar(self)
        self.bar.setObjectName("ImportProgress")
        self.bar.setAccessibleName(tr("导入进度"))
        self.bar.setRange(0, total)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.body.addWidget(self.bar)
        # Stopping is not the default: Return must never end an import by accident.
        self.stop_button = self.add_button(tr("停止"), self.request_stop)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.set_done(0)

    def set_done(self, done: int) -> None:
        self.bar.setValue(done)
        if not self.stop_requested:
            self.status.setText(tr("正在写入第 {i} / {n} 人…", i=min(done + 1, self.total), n=self.total))
            self.bar.setAccessibleDescription(self.status.text())

    def request_stop(self) -> None:
        if self.stop_requested:
            return
        self.stop_requested = True
        self.stop_button.setEnabled(False)
        self.status.setText(tr("正在停止…"))

    def reject(self) -> None:          # Esc stops, after the note being written
        self.request_stop()


def write_with_progress(parent, library, entries: list[ci.Entry], paused=lambda: False) -> Outcome:
    """``write`` with a progress window once there are enough notes to take
    a while.  ``paused()`` is true while the library is locked: nothing is
    written then, and the import goes on after it is unlocked."""
    todo = [e for e in entries if e.action in (ci.CREATE, ci.MERGE)]
    if len(todo) < PROGRESS_FROM:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return write(library, entries)
        finally:
            QApplication.restoreOverrideCursor()
    out = Outcome(skipped=len(entries) - len(todo))
    dlg = WriteProgressDialog(parent, len(todo))
    done = 0

    def tick() -> None:
        nonlocal done
        if paused():
            # Locked: the windows are hidden and nothing can be written.  A
            # stop asked for just before is handled once it is unlocked.
            timer.setInterval(PAUSED_POLL_MS)     # don't spin meanwhile
            return
        timer.setInterval(0)
        if dlg.stop_requested:
            dlg.done(QDialog.DialogCode.Rejected)
            return
        # At least one note per turn, then as many as fit in TICK_SECONDS.
        deadline = monotonic() + TICK_SECONDS
        while done < len(todo):
            _write_one(library, todo[done], out)
            done += 1
            if monotonic() >= deadline:
                break
        dlg.set_done(done)
        if done == len(todo):
            dlg.done(QDialog.DialogCode.Accepted)

    timer = QTimer(dlg)
    timer.setInterval(0)
    timer.timeout.connect(tick)
    timer.start()
    try:
        dlg.exec()
    finally:
        timer.stop()
        dlg.deleteLater()
    out.left = len(todo) - done
    out.stopped = out.left > 0
    return out


def result_message(out: Outcome) -> tuple[str, str]:
    """The title and text of the alert after an import."""
    text = tr("新建 {created} 人，合并 {merged} 人，跳过 {skipped} 人。",
              created=len(out.created), merged=len(set(out.merged)), skipped=out.skipped)
    if out.kept:
        text += trn("\n合并时有 {n} 项和库里不一样，保留了库里的。", out.kept)
    if out.failed:
        text += trn("\n{n} 人没有写入：{names}。请检查库的状态、空间和权限。", len(out.failed),
                    names=tr("、").join(out.failed[:5]) + (tr("等") if len(out.failed) > 5 else ""))
    if out.stopped:
        text += trn("\n另外 {n} 人没有导入。再导入一次同一个文件，已经导入的人会被认出来，默认跳过。", out.left)
        return tr("导入已停止"), text
    return (tr("导入完成") if not out.failed else tr("部分没有导入")), text
