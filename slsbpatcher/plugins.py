"""Reads what the armor page needs out of Skyrim SE plugins: ARMO, ARMA and KYWD records.

Read only, and only those three groups, so a load order of two thousand plugins takes seconds.
A record is known by (local FormID, defining plugin), the way KID writes it: 0x800~Plugin.esp.
The last active plugin that holds a record wins, as in the game.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

WANTED = (b"ARMO", b"ARMA", b"KYWD")
LIGHT, LOCALIZED = 0x200, 0x80           # TES4 record flags
COMPRESSED, DELETED, NOT_PLAYABLE = 0x40000, 0x20, 0x4  # record flags
DEFAULT_RACE = (0x19, "skyrim.esm")

FormKey = tuple[int, str]  # local FormID, defining plugin in lower case


class PluginError(Exception):
    pass


@dataclass
class Plugin:
    name: str
    masters: list[str]
    light: bool
    localized: bool


@dataclass
class Armor:
    key: FormKey
    plugin: str                     # defining plugin, original case
    winner: str                     # the plugin whose copy of the record the game uses
    editor_id: str = ""
    name: str = ""
    slots: frozenset[int] = frozenset()
    armor_type: int = 2             # 0 light, 1 heavy, 2 clothing
    rating: float = 0.0
    weight: float = 0.0
    enchantment: FormKey | None = None
    template: FormKey | None = None
    race: FormKey | None = None
    keywords: list[FormKey] = field(default_factory=list)
    addons: list[FormKey] = field(default_factory=list)
    playable: bool = True

    @property
    def form_id(self) -> str:
        return f"0x{self.key[0]:X}~{self.plugin}"


@dataclass
class Addon:
    key: FormKey
    slots: frozenset[int] = frozenset()
    races: list[FormKey] = field(default_factory=list)
    male: str = ""
    female: str = ""


@dataclass
class Records:
    armors: dict[FormKey, Armor] = field(default_factory=dict)
    addons: dict[FormKey, Addon] = field(default_factory=dict)
    keywords: dict[FormKey, str] = field(default_factory=dict)  # -> EditorID
    plugins: list[str] = field(default_factory=list)            # active, in load order
    problems: list[str] = field(default_factory=list)
    _ids: dict[str, FormKey] = field(default_factory=dict, repr=False)

    def keyword_ids(self) -> dict[str, FormKey]:
        """EditorID, lower case -> record; the last one in the load order where several share it."""
        if not self._ids:
            self._ids = {editor_id.lower(): key for key, editor_id in self.keywords.items() if editor_id}
        return self._ids


def _slots(mask: int) -> frozenset[int]:
    return frozenset(30 + bit for bit in range(32) if mask >> bit & 1)


def _text(raw: bytes) -> str:
    raw = raw.split(b"\0", 1)[0]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def _subrecords(raw: bytes):
    at, end, big = 0, len(raw), None
    while at + 6 <= end:
        kind = raw[at:at + 4]
        size, = struct.unpack_from("<H", raw, at + 4)
        at += 6
        if kind == b"XXXX":  # the next subrecord is longer than its 16-bit size can say
            big, = struct.unpack_from("<I", raw, at)
            at += size
            continue
        if big is not None:
            size, big = big, None
        yield kind, raw[at:at + size]
        at += size


def read_plugin(path: Path) -> tuple[Plugin, list[tuple[bytes, int, int, bytes]]]:
    """The plugin's header and its raw (type, flags, FormID, data) records of the wanted types."""
    records = []
    with open(path, "rb") as f:
        head = f.read(24)
        if len(head) < 24 or head[:4] != b"TES4":
            raise PluginError("not a Skyrim plugin")
        size, flags = struct.unpack_from("<II", head, 4)
        masters = [_text(data) for kind, data in _subrecords(f.read(size)) if kind == b"MAST"]
        plugin = Plugin(path.name, masters, bool(flags & LIGHT) or path.suffix.lower() == ".esl",
                        bool(flags & LOCALIZED))
        while len(head := f.read(24)) == 24:
            if head[:4] != b"GRUP":
                raise PluginError("damaged: a record outside its group")
            size, = struct.unpack_from("<I", head, 4)
            if size < 24:
                raise PluginError("damaged: a group with no size")
            if head[8:12] not in WANTED:
                f.seek(size - 24, 1)
                continue
            block, at = f.read(size - 24), 0
            while at + 24 <= len(block):
                kind = block[at:at + 4]
                length, flags, form_id = struct.unpack_from("<III", block, at + 4)
                if kind == b"GRUP":  # none of these three types nests groups
                    at += max(length, 24)
                    continue
                records.append((kind, flags, form_id, block[at + 24:at + 24 + length]))
                at += 24 + length
    return plugin, records


def _data(flags: int, raw: bytes) -> bytes:
    return zlib.decompress(raw[4:]) if flags & COMPRESSED and len(raw) > 4 else raw


def load(paths: list[Path]) -> Records:
    """The winning ARMO, ARMA and KYWD records of these plugins, given in load order."""
    out = Records()
    light: dict[str, bool] = {}
    names: dict[str, str] = {}
    raws: dict[bytes, dict[FormKey, tuple]] = {kind: {} for kind in WANTED}
    for path in paths:
        try:
            plugin, records = read_plugin(path)
        except (OSError, PluginError, struct.error) as error:
            out.problems.append(f"{path.name}: not read, {error}")
            continue
        out.plugins.append(plugin.name)
        light[plugin.name.lower()] = plugin.light
        names[plugin.name.lower()] = plugin.name
        owners = [m.lower() for m in plugin.masters] + [plugin.name.lower()]

        def key_of(form_id: int, owners=owners) -> FormKey:
            owner = owners[min(form_id >> 24, len(owners) - 1)]
            return form_id & (0xFFF if light.get(owner) else 0xFFFFFF), owner

        for kind, flags, form_id, raw in records:
            raws[kind][key_of(form_id)] = (flags, raw, key_of, plugin)

    for kind, items in raws.items():
        for key, (flags, raw, key_of, plugin) in items.items():
            if flags & DELETED:
                continue
            try:
                data = _data(flags, raw)
                if kind == b"KYWD":
                    out.keywords[key] = next((_text(d) for k, d in _subrecords(data) if k == b"EDID"), "")
                elif kind == b"ARMA":
                    out.addons[key] = _addon(key, data, key_of)
                else:
                    armor = Armor(key, names.get(key[1], key[1]), plugin.name, playable=not flags & NOT_PLAYABLE)
                    _armor(armor, data, key_of, plugin.localized)
                    out.armors[key] = armor
            except (struct.error, zlib.error) as error:
                out.problems.append(f"{plugin.name}: {kind.decode()} 0x{key[0]:X} not read, {error}")
    return out


def _addon(key: FormKey, data: bytes, key_of) -> Addon:
    addon = Addon(key)
    for kind, raw in _subrecords(data):
        if kind in (b"BOD2", b"BODT"):
            addon.slots = _slots(struct.unpack_from("<I", raw)[0])
        elif kind == b"RNAM" and len(raw) >= 4:
            addon.races.insert(0, key_of(struct.unpack_from("<I", raw)[0]))
        elif kind == b"MODL" and len(raw) == 4:
            addon.races.append(key_of(struct.unpack_from("<I", raw)[0]))
        elif kind == b"MOD2":
            addon.male = _text(raw)
        elif kind == b"MOD3":
            addon.female = _text(raw)
    return addon


def _armor(armor: Armor, data: bytes, key_of, localized: bool) -> None:
    def ref(raw: bytes) -> FormKey | None:
        form_id, = struct.unpack_from("<I", raw)
        return key_of(form_id) if form_id else None

    for kind, raw in _subrecords(data):
        if kind == b"EDID":
            armor.editor_id = _text(raw)
        elif kind == b"FULL" and not localized:  # a localized plugin holds an id into its string files
            armor.name = _text(raw)
        elif kind == b"BOD2" or kind == b"BODT":
            armor.slots = _slots(struct.unpack_from("<I", raw)[0])
            at = 4 if kind == b"BOD2" else 8
            if len(raw) >= at + 4:
                armor.armor_type = struct.unpack_from("<I", raw, at)[0]
        elif kind == b"KWDA":
            armor.keywords = [key_of(i) for i in struct.unpack_from(f"<{len(raw) // 4}I", raw)]
        elif kind == b"MODL" and len(raw) == 4:
            armor.addons.append(key_of(struct.unpack_from("<I", raw)[0]))
        elif kind == b"RNAM":
            armor.race = ref(raw)
        elif kind == b"EITM":
            armor.enchantment = ref(raw)
        elif kind == b"TNAM":
            armor.template = ref(raw)
        elif kind == b"DNAM":
            armor.rating = struct.unpack_from("<I", raw)[0] / 100
        elif kind == b"DATA" and len(raw) >= 8:
            armor.weight = struct.unpack_from("<f", raw, 4)[0]
