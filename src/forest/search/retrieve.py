"""Choosing which person notes go into a model request.

Priority, highest first:
  1. people the user picked by hand
  2. people with a tag the user picked
  3. people whose name, alias or file name appears in the question
  4. keyword scoring over names, aliases, tags and body

Notes are added in that order until the token budget is used up.  A note
that does not fit whole is shortened (frontmatter, 一句话, 关心的事 and the
latest 10 lines of 往来记录); if even that does not fit it is skipped.  The
result lists both what was selected and what was skipped, so the interface
can show it and let the user untick notes before sending.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from ..vault import body as bodyops
from ..vault.frontmatter import split_lines, strip_eol
from ..vault.person import Person
from .tokenize import estimate_tokens, tokens

MANUAL, TAG, MENTION, KEYWORD = "manual", "tag", "mention", "keyword"
NAME_WEIGHT, TAG_WEIGHT = 5.0, 3.0
KEEP_SECTIONS = ("人物印象", "近期关注")
KEEP_CONTACT_LINES = 10
DEFAULT_RESERVE = 1024


@dataclass
class Candidate:
    person: Person
    layer: str
    score: float = 0.0
    text: str = ""
    tokens: int = 0
    truncated: bool = False


@dataclass
class Retrieval:
    selected: list[Candidate]
    skipped: list[Candidate]
    budget: int


def token_budget(context: int, system_prompt: str, question: str,
                 reserve: int = DEFAULT_RESERVE) -> int:
    left = context - estimate_tokens(system_prompt) - estimate_tokens(question) - reserve
    return max(0, left)


def shortened_text(person: Person) -> str:
    """Frontmatter, 一句话, 关心的事 and the first lines of 往来记录."""
    doc = person.doc
    head = ""
    if doc.has_frontmatter:
        head = doc.open_line + "".join(l.raw for l in doc.lines) + doc.close_line
    lines = split_lines(doc.body)
    parts = [head]
    for name in KEEP_SECTIONS:
        sec = bodyops.find_section(lines, name)
        if sec:
            parts.append("".join(lines[sec.heading:sec.end]))
    sec = bodyops.find_section(lines, bodyops.CONTACTS)
    if sec:
        kept = [lines[sec.heading]]
        n = 0
        for raw in lines[sec.heading + 1:sec.end]:
            if strip_eol(raw).strip():
                if n >= KEEP_CONTACT_LINES:
                    break
                n += 1
            kept.append(raw)
        parts.append("".join(kept))
    return "".join(p if p.endswith(("\n", "\r")) or not p else p + "\n" for p in parts)


def _names(p: Person) -> list[str]:
    return [p.name, *p.aliases, p.stem, p.stem.replace("-", " ")]


def _mentioned(p: Person, question: str) -> bool:
    q = question.casefold()
    for n in _names(p):
        n = n.strip().casefold()
        if len(n) < 2:
            continue
        if n.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", q):
                return True
        elif n in q:
            return True
    return False


def _without_headings(body: str) -> str:
    """Section headings come from the template and are the same in every
    note (「待跟进事项」, 「往来记录」…), so they say nothing about relevance."""
    return "".join(l for l in split_lines(body) if not l.lstrip().startswith("#"))


def keyword_scores(people: list[Person], question: str) -> dict[str, float]:
    qtok = set(tokens(question))
    if not qtok:
        return {}
    body_counts = {p.stem: Counter(tokens(_without_headings(p.body))) for p in people}
    n = len(people)
    df = Counter()
    for c in body_counts.values():
        df.update(set(c) & qtok)
    scores: dict[str, float] = {}
    for p in people:
        name_tok = Counter(t for s in [p.name, *p.aliases, p.stem] for t in tokens(s))
        tag_tok = Counter(t for s in p.tags for t in tokens(s))
        bc = body_counts[p.stem]
        s = 0.0
        for t in qtok:
            s += NAME_WEIGHT * name_tok[t] + TAG_WEIGHT * tag_tok[t]
            if bc[t]:
                idf = math.log((n + 1) / (df[t] + 1)) + 1.0
                s += math.log(1 + bc[t]) * idf
        if s > 0:
            scores[p.stem] = s
    return scores


def rank(people: list[Person], question: str, manual: list[str] = (),
         tags: list[str] = (), max_keyword: int = 10) -> list[Candidate]:
    """Ordered candidates without any budget applied."""
    by_stem = {p.stem: p for p in people}
    out: list[Candidate] = []
    seen: set[str] = set()

    def add(p: Person, layer: str, score: float = 0.0) -> None:
        if p.stem not in seen:
            seen.add(p.stem)
            out.append(Candidate(p, layer, score))

    for stem in manual:
        if stem in by_stem:
            add(by_stem[stem], MANUAL)
    wanted = {t.casefold() for t in tags}
    if wanted:
        for p in sorted(people, key=lambda p: (p.name.casefold(), p.stem)):
            if wanted & {t.casefold() for t in p.tags}:
                add(p, TAG)
    for p in sorted(people, key=lambda p: p.stem):
        if _mentioned(p, question):
            add(p, MENTION)
    scores = keyword_scores(people, question)
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    for stem, s in ranked[:max_keyword]:
        add(by_stem[stem], KEYWORD, s)
    return out


def retrieve(people: list[Person], question: str, budget: int,
             manual: list[str] = (), tags: list[str] = (),
             max_keyword: int = 10) -> Retrieval:
    selected: list[Candidate] = []
    skipped: list[Candidate] = []
    left = budget
    for c in rank(people, question, manual, tags, max_keyword):
        full = c.person.text()
        cost = estimate_tokens(full)
        if cost <= left:
            c.text, c.tokens = full, cost
        else:
            short = shortened_text(c.person)
            cost = estimate_tokens(short)
            if cost > left:
                c.text, c.tokens = "", cost
                skipped.append(c)
                continue
            c.text, c.tokens, c.truncated = short, cost, True
        left -= c.tokens
        selected.append(c)
    return Retrieval(selected, skipped, budget)
