"""What The New Gentleman (TNG) has been told about armors, apart from keywords.

TNG reads its keywords first: an armor that has one is settled, and its own ini files and the
choices made in the game are not looked at any more. So before the armor page gives an item a TNG
keyword it has to know what those say.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .kid import form_key
from .plugins import FormKey

PLUGIN = "thenewgentleman.esp"
INI_FOLDER = ("SKSE", "Plugins", "TNG")
SETTINGS_FOLDER = ("SKSE", "Plugins")
STATUS = ("TNG_Covering", "TNG_Revealing", "TNG_RevealingOnlyWomen", "TNG_RevealingOnlyMen")  # as its settings number them
KINDS = {"covering": STATUS[0], "revealing": STATUS[1], "femalerevealing": STATUS[2], "malerevealing": STATUS[3]}


@dataclass
class Told:
    records: dict[FormKey, tuple[str, str]] = field(default_factory=dict)  # item -> (keyword it amounts to, file)
    plugins: dict[str, tuple[str, str]] = field(default_factory=dict)      # the same for all body armors of a plugin

    def about(self, item: FormKey) -> tuple[str, str] | None:
        return self.records.get(item) or self.plugins.get(item[1])


def read(files) -> Told:
    """`files`: the armor page's Files."""
    told = Told()
    for name, (path, _) in sorted(files.folder(*INI_FOLDER).items()):
        if name.endswith("tng.ini"):
            for section, key, value in _entries(path):
                match = re.fullmatch(r"(covering|revealing|femalerevealing|malerevealing)(record|mod)", key)
                if section == "armor" and match:
                    _tell(told, match[2], value, KINDS[match[1]], path.name)

    # The choices made in the game, in the settings file with the highest number.
    settings = {int(match[1] or 0): path for name, (path, _) in files.folder(*SETTINGS_FOLDER).items()
                if (match := re.fullmatch(r"thenewgentleman(\d*)\.ini", name))}
    if settings:
        path = settings[max(settings)]
        entries = list(_entries(path))
        reveals = any(key == "slot52modsarerevealing" and _yes(value) for _, key, value in entries)
        for section, key, value in entries:
            if section == "armorstatus" and value.isdigit() and int(value) < len(STATUS):
                _tell(told, "record", key, STATUS[int(value)], path.name)
            elif section == "revealingmod" and (_yes(value) or reveals):
                # TNG lists mods with slot 52 pieces here by itself. A "no" is somebody's choice only
                # where "yes" is what TNG would have put.
                _tell(told, "mod", key, STATUS[1] if _yes(value) else STATUS[0], path.name)
    return told


def _tell(told: Told, what: str, name: str, keyword: str, source: str) -> None:
    name = name.strip().strip('"').lower()
    if what == "mod":
        told.plugins.setdefault(name, (keyword, source))
    elif form_key(name):
        told.records[form_key(name)] = keyword, source


def _yes(value: str) -> bool:
    return value.lower()[:1] in ("t", "y", "1") or value.lower() == "on"


def _entries(path: Path):
    """(section, key, value) of an ini, section and key in lower case; a key may repeat."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
        elif line and line[0] not in ";#":
            key, equals, value = line.partition("=")
            if equals:
                yield section, key.strip().lower(), value.strip()
