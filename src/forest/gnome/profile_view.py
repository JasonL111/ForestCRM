"""The read-only Profile pane in the GNOME contact detail."""
from gi.repository import Adw, Gtk

from ..i18n import tr, trn
from .navigation import describe_row


def _field_row(label: str, value: str) -> Adw.PreferencesRow:
    row = Adw.ActionRow(use_markup=False, activatable=False, selectable=False,
                        subtitle_selectable=True, css_classes=["property"])
    row.set_title(label)
    row.set_subtitle(value)
    describe_row(row, tr("可选择并复制内容"))
    return row


class ProfileView(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=24,
                         valign=Gtk.Align.START)

    def clear(self):
        while child := self.get_first_child():
            self.remove(child)

    def render(self, profile):
        self.clear()
        if profile is None:
            self.append(Gtk.Label(label=tr("无法读取此资料。"), xalign=0, wrap=True))
            return
        repeat = {"once": tr("仅一次"), "weekly": tr("每周"), "monthly": tr("每月"), "yearly": tr("每年")}
        entries = []
        for entry in profile.important:
            lead = trn("提前 {n} 天提醒", entry.lead) if entry.lead else tr("当天")
            day = tr("{year}年{month}月{day}日", year=entry.date.year,
                     month=f"{entry.date.month:02}", day=f"{entry.date.day:02}")
            entries.append((entry.title, f"{day} · {repeat[entry.repeat]} · {lead}"))
        if profile.unsupported_dates:
            entries.append((tr("部分日期无法显示"), tr("已存数据没有更改。")))
        fields = {
            "Aliases": tr("别名"),
            "Tags": tr("标签"),
            "Hometown": tr("家乡"),
            "Birthday": tr("生日"),
            "Age": tr("年龄"),
            "Residence": tr("居住地"),
            "Languages": tr("语言"),
            "Email": tr("电子邮箱"),
            "Phone": tr("电话"),
            "Contact interval": tr("联系间隔"),
            "Field": tr("领域"),
            "Date met": tr("相识日期"),
            "How you met": tr("相识方式"),
            "Introduced by": tr("介绍人"),
        }
        for title, items in ((tr("基本信息"), profile.basic), (tr("重要日期"), entries),
                             (tr("其他"), profile.other)):
            if items:
                group = Adw.PreferencesGroup(title=title)
                for label, value in items:
                    if items is not entries:
                        label = fields.get(label, label)
                    group.add(_field_row(label, value))
                self.append(group)
        if self.get_first_child() is None:
            self.append(Gtk.Label(label=tr("暂无资料。"), xalign=0, wrap=True))
