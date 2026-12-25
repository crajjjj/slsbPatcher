"""What Keyword Item Distributor (KID) will do to the armors of a load order, worked out offline.

Reads the *_KID.ini files and applies the lines for armors the way KID does, so the armor page knows
which keywords an item already gets. Only the keywords asked for, and the ones their filters
depend on, are worked out.
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field
from pathlib import Path

from .plugins import Armor, FormKey, Records

PLUGIN_ENDINGS = (".esp", ".esm", ".esl")


@dataclass
class Line:
    file: str
    keyword: str      # EditorID in lower case
    form: FormKey | None  # the keyword's record; None for one that KID makes up
    filters: list[str]
    traits: list[str]


def read_lines(path: Path, records: Records) -> list[Line]:
    """The armor lines of one KID file."""
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    lines = []
    by_name = records.keyword_ids()  # of several records with one EditorID, KID finds the last
    for line in text.splitlines():
        key, equals, value = line.split(";", 1)[0].partition("=")
        if not equals or key.strip().lower() != "keyword":
            continue
        parts = [part.strip() for part in value.split("|")]
        if len(parts) < 2 or parts[1].lower() != "armor":
            continue
        parts += [""] * (5 - len(parts))
        filters, traits = ([] if part.upper() == "NONE" else [t.strip() for t in part.split(",") if t.strip()]
                           for part in parts[2:4])
        form = form_key(parts[0])
        name = (records.keywords.get(form, parts[0]) if form else parts[0]).lower()
        lines.append(Line(path.name, name, form or by_name.get(name), filters, traits))
    return lines


def form_key(term: str) -> FormKey | None:
    """`0x800~Plugin.esp` (the ending may be left out for the game's own files)."""
    match = re.fullmatch(r"(?:0x)?([0-9a-f]+)~(.+)", term.strip().lower())
    if not match:
        return None
    plugin = match.group(2).strip()
    if not plugin.endswith(PLUGIN_ENDINGS):
        plugin += ".esm"
    return int(match.group(1), 16) & 0xFFFFFF, plugin


@dataclass
class _Names:
    """All EditorIDs (or names) in one string, to look for a piece of text in all of them at once."""
    values: list[str]
    text: str = ""
    starts: list[int] = field(default_factory=list)

    def __post_init__(self):
        at = 0
        for value in self.values:
            self.starts.append(at)
            at += len(value) + 1
        self.text = "\n".join(self.values)

    def holding(self, piece: str) -> set[int]:
        found, at = set(), self.text.find(piece)
        while at >= 0:
            index = bisect.bisect_right(self.starts, at) - 1
            found.add(index)
            following = self.starts[index + 1] if index + 1 < len(self.starts) else len(self.text)
            at = self.text.find(piece, following)
        return found


class Distribution:
    """The keywords every armor ends up with: its own, and what the KID files add."""

    def __init__(self, records: Records, lines: list[Line], wanted):
        self.records = records
        self.armors: list[Armor] = list(records.armors.values())
        self.index = {armor.key: i for i, armor in enumerate(self.armors)}
        self._ids = _Names([a.editor_id.lower() for a in self.armors])
        self._names = _Names([a.name.lower() for a in self.armors])
        self._by_id: dict[str, int] = {}
        self._by_name: dict[str, set[int]] = {}
        self._by_plugin: dict[str, set[int]] = {}
        self._by_enchantment: dict[FormKey, set[int]] = {}
        self.holders: dict[str, set[int]] = {}  # keyword EditorID, lower case -> armors
        self.added: dict[int, dict[str, Line]] = {}  # armor -> keyword -> the KID line that adds it
        for i, armor in enumerate(self.armors):
            if armor.editor_id:
                self._by_id[armor.editor_id.lower()] = i
            if armor.name:
                self._by_name.setdefault(armor.name.lower(), set()).add(i)
            self._by_plugin.setdefault(armor.key[1], set()).add(i)
            if armor.enchantment:
                self._by_enchantment.setdefault(armor.enchantment, set()).add(i)
            for key in armor.keywords:
                name = records.keywords.get(key)
                if name:
                    self.holders.setdefault(name.lower(), set()).add(i)
        self._all = set(range(len(self.armors)))
        self._cached: dict[str, set[int]] = {}
        self._run(self._needed(lines, wanted))

    def _needed(self, lines: list[Line], wanted) -> list[Line]:
        """The lines that give a wanted keyword, and those that give a keyword such a line filters
        by; a keyword comes after the ones its filters name, the way KID sorts them."""
        by_keyword: dict[str, list[Line]] = {}
        for line in lines:
            by_keyword.setdefault(line.keyword, []).append(line)
        order: list[Line] = []
        seen: set[str] = set()

        def filters_by(keyword: str) -> list[str]:
            out = []
            for term in (t.strip().lstrip("-").lower() for line in by_keyword[keyword]
                         for f in line.filters for t in f.split("+")):
                if term.startswith("*"):
                    out += [k for k in by_keyword if term[1:] in k]
                elif term in by_keyword:
                    out.append(term)
            return out

        for first in (k for k in by_keyword if wanted(k)):
            waiting = [(first, iter(filters_by(first)))] if first not in seen else []
            seen.add(first)
            while waiting:
                keyword, needs = waiting[-1]
                need = next((n for n in needs if n not in seen), None)
                if need is None:
                    order += by_keyword[keyword]
                    waiting.pop()
                else:
                    seen.add(need)
                    waiting.append((need, iter(filters_by(need))))
        return order

    def _run(self, lines: list[Line]) -> None:
        # Once is enough unless two keywords name each other; then go round until nothing changes.
        for _ in range(4):
            changed = False
            for line in lines:
                holders = self.holders.setdefault(line.keyword, set())
                new = self._matches(line) - holders
                if new:
                    changed = True
                    holders |= new
                    for i in new:
                        self.added.setdefault(i, {})[line.keyword] = line
            if not changed:
                return

    def _exact(self, term: str) -> set[int]:
        term = term.lower()
        key = form_key(term)
        if key:
            if key in self.index:
                return {self.index[key]}
            keyword = self.records.keywords.get(key)
            if keyword:
                return set(self.holders.get(keyword.lower(), ()))
            return self._by_enchantment.get(key, set())
        if term.endswith(PLUGIN_ENDINGS):
            return self._by_plugin.get(term, set())
        if term in self._by_id:
            return {self._by_id[term]}
        return self.holders.get(term, set()) | self._by_name.get(term, set())

    def _partial(self, piece: str) -> set[int]:
        piece = piece.lower()
        if not piece or ".nif" in piece:  # KID does not look at armor models
            return set()
        if piece not in self._cached:
            self._cached[piece] = self._ids.holding(piece) | self._names.holding(piece)
        found = set(self._cached[piece])
        for keyword, holders in self.holders.items():
            if piece in keyword:
                found |= holders
        return found

    def _term(self, term: str) -> set[int]:
        return self._partial(term[1:]) if term.startswith("*") else self._exact(term)

    def _matches(self, line: Line) -> set[int]:
        found = self._all
        exact, partial, together = set(), set(), set()
        has_exact = has_partial = has_together = False
        for term in line.filters:
            if "+" in term:  # all of these; of several such groups one is enough
                group = self._all
                for part in filter(None, map(str.strip, term.split("+"))):
                    group = group - self._term(part[1:].strip()) if part.startswith("-") else group & self._term(part)
                together |= group
                has_together = True
            elif term.startswith("-"):
                found = found - self._term(term[1:].strip())
            elif term.startswith("*"):
                partial |= self._partial(term[1:])
                has_partial = True
            else:
                exact |= self._exact(term)
                has_exact = True
        if has_together:
            found = found & together
        if has_exact:
            found = found & exact
        if has_partial:
            found = found & partial
        slots = {int(trait) for trait in line.traits if trait.isdigit()}
        tests = [lambda armor: bool(slots & armor.slots)] if slots else []
        tests += [test for trait in line.traits if (test := _trait(trait))]
        if tests:
            found = {i for i in found if all(test(self.armors[i]) for test in tests)}
        return found


def _trait(trait: str):
    """A test for one KID armor trait, or None for one that is not known (it then filters nothing)."""
    trait = trait.upper().replace(" ", "")
    simple = {
        "E": lambda a: a.enchantment is not None, "-E": lambda a: a.enchantment is None,
        "T": lambda a: a.template is not None, "-T": lambda a: a.template is None,
        "HEAVY": lambda a: a.armor_type == 1, "LIGHT": lambda a: a.armor_type == 0,
        "CLOTHING": lambda a: a.armor_type == 2,
    }
    if trait in simple:
        return simple[trait]
    match = re.fullmatch(r"(AR|W)\(([\d.]+)(?:[^\d.]([\d.]+))?\)", trait)
    if match:
        low, high = float(match.group(2)), float(match.group(3) or "inf")
        if match.group(1) == "AR":
            return lambda a: low <= a.rating <= high
        return lambda a: low <= a.weight <= high
    return None
