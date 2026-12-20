import pytest

from forest.vault import body as b

BODY = """\

## 一句话
测试

## 往来记录          （新的在最上面，每行：日期 + 场合 + 内容）
- 2027-02-06 office hour 问了样地设计
- 2027-01-14 第一节课 自我介绍

## 送礼记录
| 日期 | 送了什么 | 场合 | 反应 |
|---|---|---|---|
| 2027-02-06 | 枫糖 | office hour | 喜欢 |

## 答应过的事        （- [ ] 任务列表）
- [ ] 整理照片
- [x] 还书
* [ ] 星号也算

## 引荐
"""


def test_sections_and_titles():
    lines = b.split_lines(BODY)
    titles = [s.title for s in b.sections(lines)]
    assert titles == ["一句话", "往来记录", "送礼记录", "答应过的事", "引荐"]
    assert b.heading_title("往来记录          （新的在最上面）") == "往来记录"
    assert b.heading_title("往来记录（附注）") == "往来记录"


def test_headings_inside_code_fence_are_ignored():
    text = "## 往来记录\n```\n## 往来记录\n```\n- 2027-01-01 x\n"
    secs = b.sections(b.split_lines(text))
    assert len(secs) == 1


def test_add_contact_on_top():
    out = b.add_contact(BODY, "2027-03-01", "微信", "约了下周见")
    assert out == BODY.replace(
        "- 2027-02-06 office hour",
        "- 2027-03-01 微信 约了下周见\n- 2027-02-06 office hour",
    )


def test_add_contact_keeps_existing_bullet_style():
    body = "## 往来记录\n\n* 2027-01-01 a\n"
    assert b.add_contact(body, "2027-02-02", "", "b") == "## 往来记录\n\n* 2027-02-02 b\n* 2027-01-01 a\n"
    body = "## 往来记录\n2027-01-01 a\n"
    assert b.add_contact(body, "2027-02-02", "x") == "## 往来记录\n2027-02-02 x\n2027-01-01 a\n"


def test_add_contact_empty_section():
    body = "## 往来记录\n\n## 送礼记录\n"
    assert b.add_contact(body, "2027-03-01", "电话") == "## 往来记录\n- 2027-03-01 电话\n\n## 送礼记录\n"
    body = "## 往来记录\n## 送礼记录\n"
    assert b.add_contact(body, "2027-03-01", "电话") == "## 往来记录\n- 2027-03-01 电话\n## 送礼记录\n"


def test_add_contact_at_eof_without_newline():
    assert b.add_contact("## 往来记录", "2027-03-01", "x") == "## 往来记录\n- 2027-03-01 x"


def test_add_contact_missing_section_appends():
    out = b.add_contact("## 一句话\n测试\n", "2027-03-01", "x", "y")
    assert out == "## 一句话\n测试\n\n## 往来记录\n\n- 2027-03-01 x y\n"


def test_add_contact_crlf_and_multiline_input():
    body = "## 往来记录\r\n- 2027-01-01 a\r\n"
    out = b.add_contact(body, "2027-02-02", "场合", "第一行\n第二行", newline="\r\n")
    assert out == "## 往来记录\r\n- 2027-02-02 场合 第一行 第二行\r\n- 2027-01-01 a\r\n"


def test_legacy_gift_table_reads_as_exchanges():
    [e] = b.list_exchanges(BODY)
    assert (e.date, e.kind, e.item, e.occasion, e.note, e.amount) == (
        "2027-02-06", "送礼", "枫糖", "office hour", "喜欢", "")
    assert e.given and not e.received and e.raw == "| 2027-02-06 | 枫糖 | office hour | 喜欢 |"


def test_add_exchange_to_legacy_table_adds_type_column():
    out = b.add_exchange(BODY, "2027-03-01", "收礼", "书 | 两本", "生日")
    assert ("## 送礼记录\n"
            "| 日期 | 类型 | 送了什么 | 场合 | 反应 |\n"
            "|---|---|---|---|---|\n"
            "| 2027-02-06 | 送礼 | 枫糖 | office hour | 喜欢 |\n"
            "| 2027-03-01 | 收礼 | 书 \\| 两本 | 生日 |  |\n"
            "\n## 答应过的事") in out
    assert [(e.kind, e.item) for e in b.list_exchanges(out)] == [("送礼", "枫糖"), ("收礼", "书 | 两本")]


EXAMPLE = [
    ("2026-12-01", "送礼", "茶叶", "拜访", "喜欢清香型"),
    ("2026-12-03", "收礼", "书籍", "生日", "已致谢"),
    ("2026-12-06", "请客", "晚餐", "聚会", "四人"),
    ("2026-12-08", "受邀", "午餐", "交流", ""),
    ("2026-12-10", "帮忙", "修改简历", "求职", ""),
    ("2026-12-12", "受助", "引荐朋友", "工作", "已致谢"),
]


def test_add_exchange_creates_table_without_amount_column():
    body = "## 人情往来\n\n## 待跟进事项\n"
    for date, kind, item, occasion, note in reversed(EXAMPLE):     # out of order on purpose
        body = b.add_exchange(body, date, kind, item, occasion, note)
    assert body == (
        "## 人情往来\n\n"
        "| 日期 | 类型 | 内容 | 场合 | 备注 |\n|---|---|---|---|---|\n"
        "| 2026-12-01 | 送礼 | 茶叶 | 拜访 | 喜欢清香型 |\n"
        "| 2026-12-03 | 收礼 | 书籍 | 生日 | 已致谢 |\n"
        "| 2026-12-06 | 请客 | 晚餐 | 聚会 | 四人 |\n"
        "| 2026-12-08 | 受邀 | 午餐 | 交流 |  |\n"
        "| 2026-12-10 | 帮忙 | 修改简历 | 求职 |  |\n"
        "| 2026-12-12 | 受助 | 引荐朋友 | 工作 | 已致谢 |\n\n"
        "## 待跟进事项\n")
    rows = b.list_exchanges(body)
    assert [(e.date, e.kind, e.item, e.occasion, e.note) for e in rows] == EXAMPLE
    assert [e.given for e in rows] == [True, False, True, False, True, False]
    assert [e.received for e in rows] == [False, True, False, True, False, True]
    assert all(e.amount == "" for e in rows)


def test_first_amount_adds_the_column_and_keeps_rows():
    body = "## 人情往来\n| 日期 | 类型 | 内容 | 场合 | 备注 |\n|---|---|---|---|---|\n" \
           "| 2026-12-01 | 送礼 | 茶叶 | 拜访 | 喜欢清香型 |\n"
    out = b.add_exchange(body, "2026-12-06", "请客", "晚餐", "聚会", "四人", amount="380 元")
    assert out == ("## 人情往来\n| 日期 | 类型 | 内容 | 场合 | 金额 | 备注 |\n|---|---|---|---|---|---|\n"
                   "| 2026-12-01 | 送礼 | 茶叶 | 拜访 |  | 喜欢清香型 |\n"
                   "| 2026-12-06 | 请客 | 晚餐 | 聚会 | 380 元 | 四人 |\n")
    assert [e.amount for e in b.list_exchanges(out)] == ["", "380 元"]
    # Once there, the column stays put for rows without an amount.
    again = b.add_exchange(out, "2026-12-08", "受邀", "午餐")
    assert again.endswith("| 2026-12-08 | 受邀 | 午餐 |  |  |  |\n")


def test_amount_in_a_new_table():
    out = b.add_exchange("## 一句话\n", "2027-03-01", "收礼", "红包", "春节", amount="200")
    assert out.endswith("## 人情往来\n\n| 日期 | 类型 | 内容 | 场合 | 金额 | 备注 |\n"
                        "|---|---|---|---|---|---|\n| 2027-03-01 | 收礼 | 红包 | 春节 | 200 |  |\n")


def test_add_exchange_missing_section_and_text_in_section():
    out = b.add_exchange("## 一句话\n", "2027-03-01", "送礼", "茶叶")
    assert out.endswith("## 人情往来\n\n| 日期 | 类型 | 内容 | 场合 | 备注 |\n"
                        "|---|---|---|---|---|\n| 2027-03-01 | 送礼 | 茶叶 |  |  |\n")
    body = "## 人情往来\n先写了一句话\n## 引荐\n"
    assert b.add_exchange(body, "2027-03-01", "帮忙", "搬家") == (
        "## 人情往来\n先写了一句话\n\n| 日期 | 类型 | 内容 | 场合 | 备注 |\n"
        "|---|---|---|---|---|\n| 2027-03-01 | 帮忙 | 搬家 |  |  |\n\n## 引荐\n")


def test_add_exchange_keeps_date_order_and_crlf():
    body = ("## 人情往来\r\n| 日期 | 类型 | 内容 | 场合 | 备注 |\r\n|---|---|---|---|---|\r\n"
            "| 2027-01-01 | 送礼 | 茶 |  |  |\r\n| 2027-03-01 | 收礼 | 书 |  |  |")
    out = b.add_exchange(body, "2027-02-01", "请客", "饭", newline="\r\n")
    assert out == ("## 人情往来\r\n| 日期 | 类型 | 内容 | 场合 | 备注 |\r\n|---|---|---|---|---|\r\n"
                   "| 2027-01-01 | 送礼 | 茶 |  |  |\r\n| 2027-02-01 | 请客 | 饭 |  |  |\r\n"
                   "| 2027-03-01 | 收礼 | 书 |  |  |")
    first = b.add_exchange(body, "2026-12-31", "帮忙", "搬家", newline="\r\n")
    assert "|---|---|---|---|---|\r\n| 2026-12-31 | 帮忙 | 搬家 |  |  |\r\n| 2027-01-01" in first
    last = b.add_exchange(body, "2027-04-01", "受助", "引荐", newline="\r\n")
    assert last.endswith("| 2027-03-01 | 收礼 | 书 |  |  |\r\n| 2027-04-01 | 受助 | 引荐 |  |  |")


def test_columns_found_by_header():
    body = ("## 人情往来\n| 类型 | 日期 | 内容 | 谁付的 |\n|:--|--:|---|---|\n"
            "| 收礼 | 2027-01-01 | 茶 | 他 |\n")
    [e] = b.list_exchanges(body)
    assert (e.kind, e.date, e.item) == ("收礼", "2027-01-01", "茶")
    out = b.edit_exchange(body, e.line, e.raw, "2027-01-01", "送礼", "好茶", "拜访")
    # 场合 is added where it belongs; the unknown column keeps its text.
    assert out == ("## 人情往来\n| 类型 | 日期 | 内容 | 场合 | 谁付的 |\n|:--|--:|---|---|---|\n"
                   "| 送礼 | 2027-01-01 | 好茶 | 拜访 | 他 |\n")


def test_edit_and_delete_exchange():
    body = "## 人情往来\n\n## 待跟进事项\n"
    for date, kind, item, occasion, note in EXAMPLE[:3]:
        body = b.add_exchange(body, date, kind, item, occasion, note)
    rows = b.list_exchanges(body)
    same = b.edit_exchange(body, rows[1].line, rows[1].raw, "2026-12-03", "收礼", "书籍", "生日", "已致谢")
    assert same == body
    edited = b.edit_exchange(body, rows[1].line, rows[1].raw, "2026-12-03", "收礼", "两本书", "生日", "")
    assert edited == body.replace("| 书籍 | 生日 | 已致谢 |", "| 两本书 | 生日 |  |")
    moved = b.edit_exchange(body, rows[0].line, rows[0].raw, "2026-12-07", "送礼", "茶叶", "拜访", "")
    assert [e.item for e in b.list_exchanges(moved)] == ["书籍", "晚餐", "茶叶"]
    assert moved.count("\n") == body.count("\n")
    gone = b.delete_exchange(body, rows[1].line, rows[1].raw)
    assert gone == body.replace("| 2026-12-03 | 收礼 | 书籍 | 生日 | 已致谢 |\n", "")
    with pytest.raises(b.LineMismatch):
        b.delete_exchange(body, rows[1].line, rows[0].raw)
    with pytest.raises(b.LineMismatch):
        b.edit_exchange(body, 0, "## 人情往来", "2026-12-03", "收礼", "书")
    with pytest.raises(b.BodyError):
        b.add_exchange(body, "2026-02-30", "收礼", "书")
    with pytest.raises(b.BodyError):
        b.add_exchange(body, "2026-12-03", "收礼", "  ")


def test_exchange_rows_outside_the_table_are_left_alone():
    body = ("## 人情往来\n| 日期 | 类型 | 内容 | 场合 | 备注 |\n|---|---|---|---|---|\n"
            "| 2027-01-01 | 送礼 | 茶 |  |  |\n|  |  |  |  |  |\n\n另一张表\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert len(b.list_exchanges(body)) == 1
    out = b.add_exchange(body, "2027-02-01", "收礼", "书", amount="50")
    assert out.endswith("| a | b |\n|---|---|\n| 1 | 2 |\n")
    assert out.startswith("## 人情往来\n| 日期 | 类型 | 内容 | 场合 | 金额 | 备注 |\n|---|---|---|---|---|---|\n"
                          "| 2027-01-01 | 送礼 | 茶 |  |  |  |\n| 2027-02-01 | 收礼 | 书 |  | 50 |  |\n"
                          "|  |  |  |  |  |  |\n\n另一张表\n")
    [_, e] = b.list_exchanges(out)
    assert (e.item, e.amount) == ("书", "50")


def test_tasks_list_and_toggle():
    tasks = b.list_tasks(BODY)
    assert [(t.done, t.text) for t in tasks] == [(False, "整理照片"), (True, "还书"), (False, "星号也算")]
    out = b.set_task(BODY, tasks[0].line, tasks[0].raw, True)
    assert out == BODY.replace("- [ ] 整理照片", "- [x] 整理照片")
    out2 = b.set_task(out, tasks[1].line, tasks[1].raw, False)
    assert out2 == out.replace("- [x] 还书", "- [ ] 还书")
    assert b.set_task(BODY, tasks[1].line, tasks[1].raw, True) == BODY


def test_toggle_refuses_when_line_changed():
    tasks = b.list_tasks(BODY)
    edited = BODY.replace("- [ ] 整理照片", "- [ ] 整理照片（改过）")
    with pytest.raises(b.LineMismatch):
        b.set_task(edited, tasks[0].line, tasks[0].raw, True)
    with pytest.raises(b.LineMismatch):
        b.set_task(BODY, 999, tasks[0].raw, True)


def test_tasks_only_in_promises_section():
    body = "## 关心的事\n- [ ] 不算\n## 答应过的事\n- [ ] 算\n"
    assert [t.text for t in b.list_tasks(body)] == ["算"]


# ------------------------------------------------------------ promises
import datetime as dt  # noqa: E402

DUE = dt.date(2027, 3, 20)


@pytest.mark.parametrize("text,title,due", [
    ("寄书（截止 2027-03-20）", "寄书", DUE),
    ("寄书 (截止: 2027-03-20)", "寄书", DUE),
    ("寄书 截止：2027-03-20", "寄书", DUE),
    ("寄书 截止 2027-03-20 ", "寄书", DUE),
    ("寄书", "寄书", None),
    ("截止 2027-03-20 前寄书", "截止 2027-03-20 前寄书", None),   # not at the end
    ("（截止 2027-03-20）", "（截止 2027-03-20）", None),          # nothing left
    ("寄书（截止 2027-02-30）", "寄书（截止 2027-02-30）", None),  # no such day
])
def test_split_due(text, title, due):
    assert b.split_due(text) == (title, due)
    t = b.Task(0, b.OPEN, text, "- [ ] " + text)
    assert (t.title, t.due) == (title, due)


def test_add_task_after_the_last_one():
    out = b.add_task(BODY, "寄论文清单", DUE)
    assert out == BODY.replace("* [ ] 星号也算\n", "* [ ] 星号也算\n* [ ] 寄论文清单（截止 2027-03-20）\n")
    tasks = b.list_tasks(out)
    assert (tasks[-1].title, tasks[-1].due, tasks[-1].done) == ("寄论文清单", DUE, False)


@pytest.mark.parametrize("body,expected", [
    # The template's empty section: the heading for the user's own promises.
    ("## 答应过的事\n\n## 引荐\n", "## 答应过的事\n\n### 我答应对方的\n- [ ] 新的\n\n## 引荐\n"),
    ("## 答应过的事\n## 引荐\n", "## 答应过的事\n\n### 我答应对方的\n- [ ] 新的\n\n## 引荐\n"),
    ("## 待跟进事项\n", "## 待跟进事项\n\n### 我答应对方的\n- [ ] 新的\n"),
    ("## 待跟进事项", "## 待跟进事项\n\n### 我答应对方的\n- [ ] 新的"),
    # Text but no task yet: the heading and list after the text.
    ("## 待跟进事项\n说明\n\n## 引荐\n", "## 待跟进事项\n说明\n\n### 我答应对方的\n- [ ] 新的\n\n## 引荐\n"),
    # No section: one is added at the end.
    ("## 一句话\n测试\n", "## 一句话\n测试\n\n## 待跟进事项\n\n### 我答应对方的\n- [ ] 新的\n"),
    ("", "## 待跟进事项\n\n### 我答应对方的\n- [ ] 新的\n"),
    # A plain list right under the section is the user's own; it grows,
    # and indented, starred lists keep their bullet.
    ("## 答应过的事\n- [ ] 旧的\n\n## 引荐\n", "## 答应过的事\n- [ ] 旧的\n- [ ] 新的\n\n## 引荐\n"),
    ("## 答应过的事\n  * [x] 旧的\n", "## 答应过的事\n  * [x] 旧的\n  * [ ] 新的\n"),
    # The template's two empty headings.
    ("## 待跟进事项\n### 我答应对方的\n### 对方答应我的\n## 引荐\n",
     "## 待跟进事项\n### 我答应对方的\n- [ ] 新的\n\n### 对方答应我的\n## 引荐\n"),
    # Only the other direction so far: the user's heading goes before it.
    ("## 待跟进事项\n\n### 对方答应我的\n- [ ] 他的\n\n## 引荐\n",
     "## 待跟进事项\n\n### 我答应对方的\n- [ ] 新的\n\n### 对方答应我的\n- [ ] 他的\n\n## 引荐\n"),
])
def test_add_task_places(body, expected):
    assert b.add_task(body, "新的") == expected


def test_add_task_keeps_crlf_and_one_line():
    body = "## 答应过的事\r\n- [ ] 旧的\r\n"
    assert b.add_task(body, "两行\n合成一行", newline="\r\n") == body + "- [ ] 两行 合成一行\r\n"
    with pytest.raises(b.BodyError):
        b.add_task(body, "  \n ")


def test_edit_task_keeps_bullet_and_tick():
    body = "## 答应过的事\n  * [x] 还书 截止 2027-01-01\n- [ ] 别动\n"
    t = b.list_tasks(body)[0]
    assert b.edit_task(body, t.line, t.raw, "还两本书", DUE) == \
        "## 答应过的事\n  * [x] 还两本书（截止 2027-03-20）\n- [ ] 别动\n"
    assert b.edit_task(body, t.line, t.raw, "还书", None) == "## 答应过的事\n  * [x] 还书\n- [ ] 别动\n"
    with pytest.raises(b.LineMismatch):
        b.edit_task(body.replace("还书", "还了"), t.line, t.raw, "x")


def test_delete_task_removes_only_that_line():
    tasks = b.list_tasks(BODY)
    assert b.delete_task(BODY, tasks[1].line, tasks[1].raw) == BODY.replace("- [x] 还书\n", "")
    body = "## 答应过的事\n- [ ] 一\n- [ ] 二"
    two = b.list_tasks(body)[1]
    assert b.delete_task(body, two.line, two.raw) == "## 答应过的事\n- [ ] 一"
    with pytest.raises(b.LineMismatch):
        b.delete_task(BODY, tasks[1].line, "- [ ] 还书")


def test_new_labels_keep_legacy_notes_and_structure_compatible():
    before = ("## 一句话\r\n保留正文\r\n## 关心的事  （近况）\r\n"
              "```md\r\n## 答应过的事\r\n```\r\n"
              "## 我能帮他的\r\n## 他可能帮得上的\r\n"
              "## 送礼记录\r\n## 答应过的事\r\n- [ ] 回信")
    updated = b.current_section_headings(before)
    assert updated == ("## 人物印象\r\n保留正文\r\n## 近期关注  （近况）\r\n"
                       "```md\r\n## 答应过的事\r\n```\r\n"
                       "## 我能提供的帮助\r\n## 专长与资源\r\n"
                       "## 人情往来\r\n## 待跟进事项\r\n- [ ] 回信")
    assert b.section_text(before, "人物印象") == "## 一句话\r\n保留正文\r\n"
    assert b.section_text(updated, "一句话") == "## 人物印象\r\n保留正文\r\n"
    assert b.list_tasks(before)[0].text == b.list_tasks(updated)[0].text == "回信"
    assert "## 送礼记录" in b.add_exchange(before, "2027-03-01", "送礼", "书", newline="\r\n")
    assert b.add_exchange(updated, "2027-03-01", "送礼", "书", newline="\r\n").count("## 人情往来") == 1
    # The name between the two earlier ones still finds the same section.
    assert b.section_text("## 礼尚往来\n| x |\n", "人情往来") == "## 礼尚往来\n| x |\n"


# ------------------------------------------------- two-way follow-ups
TWO_WAY = ("## 待跟进事项\n"
           "- [ ] 没有小标题也算我的\n"
           "\n### 我答应对方的\n"
           "- [ ] 发一份资料（截止 2027-03-20）\n"
           "- [-] 下周约饭\n"
           "\n### 对方答应我的\n"
           "- [ ] 帮忙介绍朋友\n"
           "- [X] 确认活动时间\n"
           "#### 细节\n"
           "- [ ] 小标题下面还是对方的\n"
           "\n### 别的\n"
           "- [ ] 不认识的小标题算我的\n"
           "\n## 引荐\n"
           "- [ ] 别的节不算\n")


def test_follow_ups_know_who_promised_and_their_state():
    got = [(t.direction, t.state, t.title) for t in b.list_tasks(TWO_WAY)]
    assert got == [
        (b.MINE, b.OPEN, "没有小标题也算我的"),
        (b.MINE, b.OPEN, "发一份资料"),
        (b.MINE, b.CANCELLED, "下周约饭"),
        (b.THEIRS, b.OPEN, "帮忙介绍朋友"),
        (b.THEIRS, b.DONE, "确认活动时间"),
        (b.THEIRS, b.OPEN, "小标题下面还是对方的"),
        (b.MINE, b.OPEN, "不认识的小标题算我的"),
    ]
    t = b.list_tasks(TWO_WAY)[2]
    assert (t.cancelled, t.done, t.is_open) == (True, False, False)


@pytest.mark.parametrize("body,expected", [
    ("", "## 待跟进事项\n\n### 对方答应我的\n- [ ] 新的\n"),
    ("## 待跟进事项\n- [ ] 我的\n\n## 引荐\n",
     "## 待跟进事项\n- [ ] 我的\n\n### 对方答应我的\n- [ ] 新的\n\n## 引荐\n"),
    ("## 待跟进事项\n### 我答应对方的\n### 对方答应我的\n## 引荐\n",
     "## 待跟进事项\n### 我答应对方的\n### 对方答应我的\n- [ ] 新的\n\n## 引荐\n"),
    ("## 待跟进事项\r\n### 对方答应我的\r\n- [ ] 他的\r\n",
     "## 待跟进事项\r\n### 对方答应我的\r\n- [ ] 他的\r\n- [ ] 新的\r\n"),
    ("## 待跟进事项\n### 我答应对方的\n- [ ] 我的", "## 待跟进事项\n### 我答应对方的\n- [ ] 我的\n\n### 对方答应我的\n- [ ] 新的"),
])
def test_add_their_promise(body, expected):
    newline = "\r\n" if "\r\n" in body else "\n"
    out = b.add_task(body, "新的", direction=b.THEIRS, newline=newline)
    assert out == expected
    assert [(t.direction, t.title) for t in b.list_tasks(out)][-1] == (b.THEIRS, "新的")


def test_add_my_promise_goes_under_my_heading():
    out = b.add_task(TWO_WAY, "推荐一本书")
    assert out == TWO_WAY.replace("- [-] 下周约饭\n", "- [-] 下周约饭\n- [ ] 推荐一本书\n")
    with pytest.raises(b.BodyError):
        b.add_task(TWO_WAY, "x", direction="nobody")


@pytest.mark.parametrize("state,mark", [(b.DONE, "x"), (b.CANCELLED, "-"), (b.OPEN, " ")])
def test_set_state_changes_only_the_mark(state, mark):
    t = b.list_tasks(TWO_WAY)[1]
    out = b.set_state(TWO_WAY, t.line, t.raw, state)
    assert out == TWO_WAY.replace("- [ ] 发一份资料", f"- [{mark}] 发一份资料")
    with pytest.raises(b.BodyError):
        b.set_state(TWO_WAY, t.line, t.raw, "maybe")


def test_reopen_keeps_an_uppercase_x_until_it_changes():
    t = b.list_tasks(TWO_WAY)[4]
    assert b.set_state(TWO_WAY, t.line, t.raw, b.DONE) == TWO_WAY
    assert "- [ ] 确认活动时间" in b.set_state(TWO_WAY, t.line, t.raw, b.OPEN)


def test_postpone_keeps_the_first_date():
    body = "## 待跟进事项\n### 对方答应我的\n  * [ ] 给反馈（截止 2027-03-20）\n"
    t = b.list_tasks(body)[0]
    once = b.postpone_task(body, t.line, t.raw, dt.date(2027, 3, 27))
    assert once == body.replace("（截止 2027-03-20）", "（截止 2027-03-27，原定 2027-03-20）")
    t = b.list_tasks(once)[0]
    assert (t.title, t.due, t.first_due, t.postponed, t.direction) == (
        "给反馈", dt.date(2027, 3, 27), DUE, True, b.THEIRS)
    twice = b.postpone_task(once, t.line, t.raw, dt.date(2027, 4, 3))
    assert "（截止 2027-04-03，原定 2027-03-20）" in twice
    # Back to the first date: nothing left to record.
    t = b.list_tasks(twice)[0]
    assert b.postpone_task(twice, t.line, t.raw, DUE) == body
    # No date before: postponing just sets one.
    plain = "## 待跟进事项\n- [ ] 约饭\n"
    t = b.list_tasks(plain)[0]
    assert b.postpone_task(plain, t.line, t.raw, DUE) == "## 待跟进事项\n- [ ] 约饭（截止 2027-03-20）\n"
    with pytest.raises(b.LineMismatch):
        b.postpone_task(plain, t.line, "- [ ] 别的", DUE)


def test_edit_keeps_the_postponement_record():
    body = "## 待跟进事项\n- [ ] 寄书（截止 2027-03-27，原定 2027-03-20）\n"
    t = b.list_tasks(body)[0]
    assert b.edit_task(body, t.line, t.raw, "寄两本书", dt.date(2027, 3, 27)) == \
        "## 待跟进事项\n- [ ] 寄两本书（截止 2027-03-27，原定 2027-03-20）\n"
    assert b.edit_task(body, t.line, t.raw, "寄书", None) == "## 待跟进事项\n- [ ] 寄书\n"
    assert b.edit_task(body, t.line, t.raw, "寄书", DUE) == "## 待跟进事项\n- [ ] 寄书（截止 2027-03-20）\n"


@pytest.mark.parametrize("text,parsed", [
    ("寄书（截止 2027-03-27，原定 2027-03-20）", ("寄书", dt.date(2027, 3, 27), DUE)),
    ("寄书 (截止: 2027-03-27, 原定: 2027-03-20)", ("寄书", dt.date(2027, 3, 27), DUE)),
    ("寄书（截止 2027-03-20，原定 2027-03-20）", ("寄书", DUE, None)),
    ("寄书（截止 2027-03-27，原定 2027-02-30）", ("寄书（截止 2027-03-27，原定 2027-02-30）", None, None)),
    ("寄书（截止 2027-03-27，原来 2027-03-20）", ("寄书（截止 2027-03-27，原来 2027-03-20）", None, None)),
])
def test_parse_due_with_first_date(text, parsed):
    assert b.parse_due(text) == parsed
