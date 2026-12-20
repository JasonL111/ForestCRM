"""Native Today dashboard with optional actions for unlocked libraries."""
from datetime import date

from gi.repository import Adw, Gtk

from ..vault import body
from .navigation import StatusPanel, describe_row
from ..i18n import EN_, language_as, resolve, tr


_MONTHS = ("January", "February", "March", "April", "May", "June",
           "July", "August", "September", "October", "November", "December")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _date_label(day: date, when: date | None, *, ui_language: str = EN_) -> str:
    lang = resolve(ui_language)
    with language_as(lang):
        return _date_label_for_language(day, when, lang)


def _date_label_for_language(day: date, when: date | None, lang: str) -> str:
    if when is None:
        return ""
    distance = (when - day).days
    if distance == 0:
        return tr("今天")
    if distance == 1:
        return tr("明天")
    if lang != EN_:
        return when.isoformat() if when.year != day.year else f"{when.month}/{when.day}"
    label = f"{_MONTHS[when.month - 1][:3]} {when.day}"
    return f"{label}, {when.year}" if when.year != day.year else label


def _heading(day: date, lang: str) -> str:
    if lang == EN_:
        return f"{_WEEKDAYS[day.weekday()]}, {_MONTHS[day.month - 1]} {day.day}"
    return tr("{month}月{day}日", month=day.month, day=day.day)


class TodayView(Gtk.Stack):
    def __init__(self, open_contact, find_contacts, *, ui_language=EN_):
        super().__init__(vexpand=True)
        self.open_contact = open_contact
        self.decorate = None
        self.ui_language = resolve(ui_language)
        self.groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, valign=Gtk.Align.START,
                              margin_start=18, margin_end=18, margin_top=24, margin_bottom=24)
        clamp = Adw.Clamp(maximum_size=640, tightening_threshold=480)
        clamp.set_child(self.groups)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_child(clamp)
        self.add_named(scroll, "summary")
        self.status = Adw.StatusPage()
        self.status.add_css_class("compact")
        with language_as(self.ui_language):
            self.find_button = Gtk.Button(label=tr("查找联系人"), halign=Gtk.Align.CENTER)
        self.find_button.add_css_class("pill")
        self.find_button.connect("clicked", lambda *_: find_contacts())
        self.status.set_child(self.find_button)
        self.panel = StatusPanel(self.status)
        self.add_named(self.panel.view, "status")

    def render(self, day, summary=None, *, locked=False, unavailable=False):
        with language_as(self.ui_language):
            self._render(day, summary, locked=locked, unavailable=unavailable)

    def _render(self, day, summary, *, locked, unavailable):
        while child := self.groups.get_first_child():
            self.groups.remove(child)
        if locked or unavailable or summary is None or (summary.empty() and not summary.bad_fields):
            self.panel.set_icon_name("changes-prevent-symbolic" if locked else
                                      "dialog-warning-symbolic" if unavailable else
                                      "forest-preview-today-symbolic")
            self.status.set_title(tr("资料库已锁定") if locked else tr("无法读取今日") if unavailable
                                  else tr("今日暂无安排"))
            self.panel.set_description(tr("提醒已隐藏。") if locked else
                                       tr("请关闭并重新打开资料库后再试。") if unavailable else
                                       tr("暂时没有要查看的提醒或待跟进事项。"),
                                       optional=not locked and not unavailable)
            self.find_button.update_property([Gtk.AccessibleProperty.DESCRIPTION],
                                             [tr("打开联系人搜索")])
            self.find_button.set_visible(not locked and not unavailable)
            self.set_visible_child_name("status")
            return
        intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        heading = Gtk.Label(label=_heading(day, self.ui_language), xalign=0, wrap=True,
                            accessible_role=Gtk.AccessibleRole.HEADING)
        heading.update_property([Gtk.AccessibleProperty.LEVEL], [1])
        heading.add_css_class("title-1")
        intro.append(heading)
        subtitle = Gtk.Label(label=tr("联系提醒与待跟进事项"), xalign=0, wrap=True)
        subtitle.add_css_class("dim-label")
        intro.append(subtitle)
        self.groups.append(intro)
        sections = (
            # Only a planned contact carries a user-written next_reason;
            # recurring reminders have an empty reason and stay person-first.
            (tr("今天要联系"), True, tr("联系提醒"),
             [(i.person, i.reason.strip(), i.date, i) for i in summary.contacts]),
            (tr("待跟进事项"), True, "",
             [(person, task.title, task.due, task) for person, task in summary.tasks]),
            (tr("即将到来"), True, "",
             [(i.person, i.title or (tr("生日") if i.kind == "birthday"
                                      else tr("计划联系")), i.date, i) for i in summary.upcoming]),
            (tr("好久不见"), False, "",
             [(i.person, tr("该问候了"), i.last, i) for i in summary.quiet]),
            (tr("最近互动"), False, "",
             [(i.person, tr("上次联系"), i.last, None) for i in summary.recent]),
            (tr("待检查"), False, "",
             [(person, tr("日期或提醒无效"), None, None) for person, _ in summary.bad_fields]),
        )
        for title, action_first, empty_detail, items in sections:
            if not items:
                continue
            group = Adw.PreferencesGroup(title=title)
            self.groups.append(group)
            for person, detail, when, item in items:
                # The next action or occasion is what distinguishes agenda entries.
                title_text, context = ((detail, person.name) if action_first and detail
                                       else (person.name, detail or empty_detail))
                date_text = _date_label_for_language(day, when, self.ui_language)
                direction = ""
                if isinstance(item, body.Task):
                    direction = tr("我答应对方的") if item.direction == body.MINE else tr("对方答应我的")
                label = " · ".join(filter(None, (context, direction, date_text)))
                row = Adw.ActionRow(use_markup=False, activatable=True)
                row.set_title(title_text)
                row.set_subtitle(label)
                describe_row(row, tr("打开联系人"))
                if direction:
                    row.reset_relation(Gtk.AccessibleRelation.LABELLED_BY)
                    row.update_property([Gtk.AccessibleProperty.LABEL], [f"{title_text} · {direction}"])
                chevron = Gtk.Image(icon_name="go-next-symbolic", valign=Gtk.Align.CENTER)
                chevron.add_css_class("dim-label")
                if self.decorate and item is not None:
                    self.decorate(row, person, item)
                else:
                    row.add_suffix(chevron)
                row.connect("activated", lambda _, key=person.stem: self.open_contact(key))
                group.add(row)
        self.set_visible_child_name("summary")
