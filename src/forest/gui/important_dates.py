"""Editor for one important date; all information stays in the local library.

It has the shape of every other form in forest (HIG Alerts and Sheets): a
bold title, the fields in a card, the error next to the field it is about,
and Cancel beside a named action (添加 / 保存) that is the default button on
the trailing side.
"""

from PySide6.QtWidgets import QLineEdit

from ..important_dates import MAX_LEAD, REPEATS, ImportantDate, full_date
from ..i18n import tr, tr_noop, trn
from .dialogs import _FormDialog
from .widgets import ChevronCombo, DateEdit, Stepper

REPEAT_LABELS = dict(zip(REPEATS, (
    tr_noop("不重复"), tr_noop("每周"), tr_noop("每月"), tr_noop("每年"),
)))


def lead_label(days: int) -> str:
    return trn("提前 {n} 天", days) if days else tr("当天提醒")


class DateDialog(_FormDialog):
    def __init__(self, parent, today, current: ImportantDate | None = None):
        super().__init__(parent, tr("编辑重要日期") if current else tr("添加重要日期"),
                         tr("到了日子会列在「今天」里。只存在这个人的笔记里。"),
                         tr("保存") if current else tr("添加"))
        self.entry = None
        self.title = QLineEdit(current.title if current else "", self)
        self.title.setMaxLength(120)
        self.title.setPlaceholderText(tr("如：生日、纪念日、忌日"))
        self.add_row(tr("名称"), self.title)
        self.day = DateEdit(self)
        self.day.setText((current.date if current else today).isoformat())
        self.add_row(tr("日期"), self.day)
        self.repeat = ChevronCombo(self)
        for repeat, label in REPEAT_LABELS.items():
            self.repeat.addItem(tr(label), repeat)
        self.repeat.setCurrentIndex(self.repeat.findData(current.repeat if current else "yearly"))
        self.add_row(tr("重复"), self.repeat)
        self.lead = Stepper(self)
        self.lead.setRange(0, MAX_LEAD)
        self.lead.setValue(current.lead if current else 7)
        self.lead.setSuffix(tr(" 天"))
        self.lead.setSpecialValueText(tr("当天"))
        self.add_row(tr("提前提醒"), self.lead)
        self.title.setFocus()

    def validate(self) -> str:
        title = self.title.text().strip()
        if not title or not title.isprintable():
            return self.fail(self.title, tr("请填写名称"))
        if not self.day.text().strip() or not self.day.is_valid() or full_date(self.day.text()) is None:
            return self.fail(self.day, tr("日期要写成 YYYY-MM-DD"))
        return ""

    def accept(self) -> None:
        self.entry = ImportantDate(self.title.text().strip(), full_date(self.day.text()),
                                   self.repeat.currentData(), self.lead.value())
        super().accept()
