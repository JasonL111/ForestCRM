import pytest

from forest.search.retrieve import (
    KEYWORD, MANUAL, MENTION, TAG, rank, retrieve, shortened_text, token_budget,
)
from forest.search.tokenize import estimate_tokens, tokens
from forest.vault import Library


@pytest.fixture
def people(lib_dir):
    return Library(lib_dir).scan().people


def test_tokens_chinese_bigrams_and_english_words():
    assert tokens("测树学") == ["测树", "树学"]
    assert tokens("林") == ["林"]
    assert tokens("Forestry and LiDAR, 2027!") == ["forestry", "lidar", "2027"]
    assert "他的" not in tokens("他的生日是哪天")
    assert "生日" in tokens("他的生日是哪天")
    assert tokens("ＬｉＤＡＲ") == ["lidar"]           # full-width folded


def test_estimate_tokens_is_conservative():
    assert estimate_tokens("中文四字") == 4
    assert estimate_tokens("abcdef") == 2
    assert estimate_tokens("") == 0


def test_token_budget():
    assert token_budget(8192, "x" * 300, "问题", reserve=1024) == 8192 - 100 - 2 - 1024
    assert token_budget(100, "x" * 3000, "q") == 0


def test_priority_layers(people):
    order = rank(people, "小王最近在忙什么？", manual=["lena-fischer"], tags=["校友"])
    layers = [(c.person.stem, c.layer) for c in order]
    assert layers[0] == ("lena-fischer", MANUAL)
    assert layers[1] == ("chen-yu", TAG)
    assert ("wang-xiao", MENTION) in layers
    assert len({s for s, _ in layers}) == len(layers)   # no duplicates


def test_mentions_by_name_alias_and_filename(people):
    def mentioned(q):
        return {c.person.stem for c in rank(people, q) if c.layer == MENTION}
    assert mentioned("摩根教授最近怎么样") == {"alex-morgan"}
    assert mentioned("ask alex morgan about thinning") == {"alex-morgan"}
    assert mentioned("lena-fischer 的简历") == {"lena-fischer"}
    assert mentioned("雨哥的种植园怎么样") == {"chen-yu"}   # alias from a block list
    assert mentioned("Alexander") == set()             # word boundary for Latin names


def test_keyword_scoring(people):
    order = rank(people, "谁在做无人机遥感？")
    kw = [c for c in order if c.layer == KEYWORD]
    assert kw and kw[0].person.stem == "wang-xiao"
    order = rank(people, "LiDAR internship")
    assert order[0].person.stem == "lena-fischer"
    assert rank(people, "的了吗") == []


def test_budget_selects_skips_and_truncates(people):
    whole = retrieve(people, "种植园", budget=100_000, manual=["chen-yu"])
    assert whole.selected[0].person.stem == "chen-yu"
    assert not whole.selected[0].truncated
    assert whole.selected[0].text == whole.selected[0].person.text()

    alex = next(p for p in people if p.stem == "alex-morgan")
    full_cost = estimate_tokens(alex.text())
    short = shortened_text(alex)
    short_cost = estimate_tokens(short)
    assert short_cost < full_cost
    r = retrieve(people, "x", budget=short_cost, manual=["alex-morgan"])
    assert r.selected[0].truncated and r.selected[0].text == short
    assert "## 送礼记录" not in short and "## 一句话" in short and "2027-02-06 office hour" in short

    tiny = retrieve(people, "x", budget=5, manual=["alex-morgan"])
    assert tiny.selected == [] and tiny.skipped[0].person.stem == "alex-morgan"


def test_shortened_keeps_only_latest_contacts(lib_dir):
    lib = Library(lib_dir)
    p = lib.load(lib_dir / "people" / "alex-morgan.md")
    import datetime as dt
    for d in range(1, 16):
        p.record_contact(dt.date(2027, 3, d), "", f"第{d}次")
    short = shortened_text(p)
    assert "第15次" in short and "第6次" in short and "第5次" not in short
