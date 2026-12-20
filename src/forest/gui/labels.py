"""Every name the 资料 page shows for a frontmatter key, in one place.

Only what is shown changes: the keys in a person file stay as written, so
old libraries and other tools keep working.  ``field_label`` turns a key into
its label (translated where shown); ``key_for_name`` goes the other way for
「添加资料」, so typing 「生日」 or "Birthday" finds ``birthday`` instead of
adding a second field, whichever language the interface is in.
"""

from __future__ import annotations

import re

from ..i18n import tr, tr_noop
from ..i18n.en import EN

# Built-in fields, always shown on the 资料 page (except the hidden ones).
FIELD_LABELS: dict[str, str] = {
    "name": tr_noop("姓名"),
    "aliases": tr_noop("别名"),
    "tags": tr_noop("标签"),
    "email": tr_noop("邮箱"),
    "phone": tr_noop("手机"),
    "contact_every": tr_noop("联系频率"),
    "role": tr_noop("职位"),
    "org": tr_noop("单位"),
    "field": tr_noop("领域"),
    "met": tr_noop("认识日期"),
    "met_via": tr_noop("经过"),
    "introduced_by": tr_noop("介绍人"),
    "hometown": tr_noop("家乡"),
    "birthday": tr_noop("生日"),
    "location": tr_noop("常驻地"),
    "language": tr_noop("语言"),
    "last_contact": tr_noop("上次联系"),
    "next_contact": tr_noop("下次联系"),
    "next_reason": tr_noop("理由"),
}

GROUP_IDENTITY, GROUP_CONTACT, GROUP_WORK, GROUP_INFO, GROUP_OTHER = (
    tr_noop("身份"), tr_noop("联系方式"), tr_noop("工作"), tr_noop("基本信息"), tr_noop("其他"))
PROMISES = tr_noop("待跟进事项")

# Keys people often add by hand.  A key here shows only when a file has it.
# Matching ignores case, and "-", "_" or spaces between words.  No label here
# repeats a built-in field's, so two rows never read the same.
EXTRA_LABELS: dict[str, str] = {
    "timezone": tr_noop("时区"),         # was built in until 常驻地 took its place
    "nickname": tr_noop("昵称"), "gender": tr_noop("性别"), "pronouns": tr_noop("代词"), "age": tr_noop("年龄"),
    "birthplace": tr_noop("出生地"), "city": tr_noop("城市"), "country": tr_noop("国家"),
    "address": tr_noop("地址"), "home_address": tr_noop("家庭住址"), "nationality": tr_noop("国籍"),
    "school": tr_noop("学校"), "university": tr_noop("大学"), "college": tr_noop("学院"), "major": tr_noop("专业"),
    "degree": tr_noop("学位"), "education": tr_noop("教育背景"), "graduation": tr_noop("毕业年份"),
    "class": tr_noop("班级"), "company": tr_noop("公司"), "department": tr_noop("部门"), "title": tr_noop("职称"),
    "position": tr_noop("岗位"), "industry": tr_noop("行业"), "website": tr_noop("网站"), "homepage": tr_noop("主页"),
    "blog": tr_noop("博客"), "wechat": tr_noop("微信"), "weixin": tr_noop("微信"), "qq": "QQ",
    "linkedin": "LinkedIn", "twitter": "Twitter", "github": "GitHub",
    "weibo": tr_noop("微博"), "telegram": "Telegram", "whatsapp": "WhatsApp",
    "tel": tr_noop("电话"), "telephone": tr_noop("电话"),
    "work_phone": tr_noop("工作电话"), "home_phone": tr_noop("家庭电话"), "fax": tr_noop("传真"),
    "work_email": tr_noop("工作邮箱"), "personal_email": tr_noop("私人邮箱"),
    "spouse": tr_noop("配偶"), "partner": tr_noop("伴侣"), "children": tr_noop("子女"), "kids": tr_noop("子女"),
    "family": tr_noop("家人"), "hobbies": tr_noop("爱好"), "interests": tr_noop("兴趣"), "food": tr_noop("饮食"),
    "diet": tr_noop("饮食"), "allergies": tr_noop("过敏"), "religion": tr_noop("宗教"),
    "anniversary": tr_noop("纪念日"), "notes": tr_noop("备注"), "note": tr_noop("备注"), "source": tr_noop("来源"),
    "status": tr_noop("状态"), "relationship": tr_noop("关系"), "relation": tr_noop("关系"),
}

# Empty fields with these keys are not shown: they come from older templates
# and are no longer built in.  A filled-in one shows under 其他 like any other.
RETIRED_WHEN_EMPTY = {"timezone"}

PLACEHOLDERS = {"email": tr_noop("添加邮箱…"), "phone": tr_noop("添加号码…")}
BAD_HINTS = {"email": tr_noop("要像 name@example.com"), "phone": tr_noop("至少要有 3 位数字")}

# 「添加资料」
ADD_FIELD = tr_noop("＋ 添加资料…")
ADD_FIELD_TITLE = tr_noop("添加资料")
ADD_FIELD_TEXT = tr_noop("新的一项会加在「其他」最下面。名称可以写中文，比如「微信」或「爱吃的菜」。")
ADD_FIELD_NAME, ADD_FIELD_VALUE = tr_noop("名称"), tr_noop("内容")
ADD_FIELD_OK = tr_noop("添加")
REMOVE_FIELD_TIP = tr_noop("删除这一项（保存后生效）")
ERR_NAME_EMPTY = tr_noop("请填写名称")
ERR_NAME_FORM = tr_noop("名称只能用文字、数字、- 和 _，并且不能以数字开头")
MSG_FIELD_EXISTS = tr_noop("「{label}」已经有了，已经填进去")


def _norm(key: str) -> str:
    return "_".join(key.casefold().replace("-", " ").replace("_", " ").split())


def field_label(key: str) -> str:
    """The label for a frontmatter key in the interface language; an
    unknown key as written."""
    if key in FIELD_LABELS:
        return tr(FIELD_LABELS[key])
    norm = _norm(key)
    label = FIELD_LABELS.get(norm) or EXTRA_LABELS.get(norm)
    return tr(label) if label else key


def _names(label: str) -> list[str]:
    """A label as it reads in Chinese and in English, so either finds the key."""
    english = EN.get(label, label)
    return [_norm(label), _norm(english if isinstance(english, str) else english[0])]


_BY_NAME: dict[str, str] = {}
for _k, _lab in EXTRA_LABELS.items():            # the first key for a label wins
    for _n in _names(_lab):
        _BY_NAME.setdefault(_n, _k)
    _BY_NAME[_k] = _k
for _k, _lab in FIELD_LABELS.items():            # built-ins win over everything
    for _n in _names(_lab):
        _BY_NAME[_n] = _k
    _BY_NAME[_k] = _k
_KEY_OK = re.compile(r"^[^\W\d][\w\-]*$")


def key_for_name(name: str, existing: list[str] = ()) -> str | None:
    """The key to store a field the user named ``name`` under.

    A label or key we know maps to its key (「生日」 → ``birthday``); a key
    already in the file, written another way, is reused; anything else is the
    name itself with spaces turned into ``_``.  None if it can't be a key."""
    norm = _norm(name)
    if not norm:
        return None
    for k in existing:
        if _norm(k) == norm or _norm(field_label(k)) == norm:
            return k
    if norm in _BY_NAME:
        return _BY_NAME[norm]
    key = "_".join(name.split())
    return key if _KEY_OK.match(key) else None
