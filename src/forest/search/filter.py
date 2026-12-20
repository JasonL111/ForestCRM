"""Filtering the people list by a search box and a tag."""

from __future__ import annotations

from ..vault.person import Person


def all_tags(people: list[Person]) -> list[str]:
    seen: dict[str, str] = {}
    for p in people:
        for t in p.tags:
            seen.setdefault(t.casefold(), t)
    return sorted(seen.values(), key=str.casefold)


def search_text(person: Person) -> str:
    return "\n".join([person.name, *person.aliases, person.stem, person.profile_text(),
                      person.body]).casefold()


def matches(person: Person, query: str, tag: str | None = None) -> bool:
    """Every word of ``query`` must occur in the name, an alias, the file
    name, another 资料 field (org, hometown, email, …) or the body."""
    if tag and tag.casefold() not in {t.casefold() for t in person.tags}:
        return False
    words = query.casefold().split()
    if not words:
        return True
    hay = search_text(person)
    return all(w in hay for w in words)


def filter_people(people: list[Person], query: str, tag: str | None = None) -> list[Person]:
    out = [p for p in people if matches(p, query, tag)]
    return sorted(out, key=lambda p: (p.name.casefold(), p.stem))
