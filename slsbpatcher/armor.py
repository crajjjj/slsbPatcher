"""The armor page: gives outfits that show skin their Advanced Nudity Detection (AND), SexLab
Aroused (SLA), The New Gentleman (TNG), Schlongs of Skyrim (SOS), Skyrim Pubic Hair (SPH), Clothing
and Armor Exposure (CAEKD) and Outfit Recognition Framework (ORF) keywords, by measuring their
meshes, and any item the keywords somebody picks for it by hand.

These mods go by keywords on the item, and an outfit without any counts as covering everything.
`scan()` finds what women wear in the load order, works out which keywords each item has already
(its own, and those of the installed KID files), and measures the ones with a gap. `execute()`
decides the keywords and writes one Keyword Item Distributor file, slsbPatcher_Armor_KID.ini, which
KID applies at every game start: no plugin, nothing in the save.
"""
from __future__ import annotations

import json
import logging
import os
import re
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import __version__, bsa, coverage, engine, gamedata, i18n, install, kid, plugins, preview, tng
from .coverage import BARE_BELOW, IN_HAIR, Measured
from .nif import Nif, NifError

log = logging.getLogger("slsbpatcher")

_ = i18n._
_fmt = i18n._fmt
# Reports and the log stay English, so what goes into them and into the window is English text
# that knows its translation (_lazy), or a table entry marked for the translators (N_).
N_ = i18n.N_
_lazy = i18n.lazy
_lazy_n = i18n.lazy_n

KID_FILE = "slsbPatcher_Armor_KID.ini"
KID_DLL = "SKSE/Plugins/po3_KeywordItemDistributor.dll"
KID_FOLDER = "KeywordItemDistributor"  # the only place KID 5 reads; KID 4 reads only the Data folder itself
BODY = "meshes/actors/character/character assets/femalebody_1.nif"
UBE_BODY = "meshes/!ube/body/femalebody_tangent_1.nif"
BODY_SLOT, FEET_SLOT, GENITAL_SLOT = 32, 37, coverage.GENITAL_SLOT
BASE_PLUGINS = ("skyrim.esm", "update.esm", "dawnguard.esm", "hearthfires.esm", "dragonborn.esm")
# DefaultRace, and the playable human races, for outfits whose mesh names them one by one.
HUMANS = {plugins.DEFAULT_RACE} | {(i, "skyrim.esm") for i in (0x13741, 0x13744, 0x13746, 0x13748)}
UBE = "ube_allrace.esp"  # the plugin with UBE's races, which wear only what is made for them
# Meshes of bodies, not of clothes. UBE keeps its own, and its versions of the game's, in a folder of its own.
BODIES = ("meshes/actors/", *(f"meshes/!ube/{folder}/" for folder in ("actors", "body", "feet", "hands", "sos_addon")))
# Head, hair, hands, neck, feet, shield, tail, face, back: a piece in only these is no bra or panties.
AWAY = frozenset({30, 31, *range(33, 46), 47, 55})
# What a slot is for. Up to 43 the game says so itself; from 44 on it is the custom modders agreed on
# (the Creation Kit wiki's list), which a mod may ignore: Devious Devices wears its corsets in 58.
SLOT_NAMES = {30: N_("head"), 31: N_("hair"), 32: N_("body"), 33: N_("hands"), 34: N_("forearms"), 35: N_("amulet"),
              36: N_("ring"), 37: N_("feet"), 38: N_("calves"), 39: N_("shield"), 40: N_("tail"), 41: N_("long hair"),
              42: N_("circlet"), 43: N_("ears"), 44: N_("face"), 45: N_("neck"), 46: N_("chest"), 47: N_("back"),
              48: N_("misc"), 49: N_("pelvis"), 50: N_("severed head"), 51: N_("decapitation"), 52: N_("pelvis, under"),
              53: N_("legs"), 54: N_("legs, under"), 55: N_("face, jewelry"), 56: N_("chest, under"), 57: N_("shoulders"),
              58: N_("arms, under"), 59: N_("arms"), 60: N_("misc"), 61: N_("effects")}
# Never tagged, whatever the mesh shows: these keywords drive sexual content.
MINOR = re.compile(r"[Cc]hild|CHILD|[Tt]eenage|TEENAGE|(?<![A-Za-z])[Tt]eens?(?![a-z])|(?<=[a-z])Teen(?![a-z])|"
                   r"[Tt]oddler|[Ll]oli|[Ss]hota|(?<![A-Za-z])[Kk]ids?(?![a-z])|[Uu]nderage")
# Restraints: by their keywords, or, as an unlocked one has none, by what they are called and made of.
DEVICE_KEYWORDS = ("zad_", "zbf")
DEVICE = re.compile(r"chastity|harness|shackle|restraint|devious|zadx?_|zaz", re.IGNORECASE)
# Piercings must not say that they cover what they are worn on: that would hide them.
JEWELRY = re.compile(r"pierc|jewel", re.IGNORECASE)
AND, SLA, TNG, SOS = "Advanced Nudity Detection", "SexLab Aroused", "The New Gentleman", "Schlongs of Skyrim"
SPH, CAEKD, ORF = "Skyrim Pubic Hair", "Clothing and Armor Exposure", "Outfit Recognition Framework"
FAMILIES = (AND, SLA, TNG, SOS, SPH, CAEKD, ORF)
# The plugins a family's keywords belong to. Armor mods ship copies of some, so that they work with
# and without the mod itself; a copy has the same EditorID but is another record.
HOME = {AND: "advanced nudity detection.es", SLA: "sexlabaroused.es", TNG: "thenewgentleman.es", SOS: "schlongs of skyrim",
        SPH: "sph - skyrim pubic hair.es", CAEKD: "caekd", ORF: "outfit recognition framework.es"}
# What the measurement gives out, and when. Each can be turned off in the options.
MEASURED = {
    AND: (("AND_EffectivelyNaked", N_("chest, groin and butt are bare")),
          ("AND_ArmorTop", N_("covers the chest")),
          ("AND_Bra", N_("covers the chest, not the belly and the back")),
          ("AND_ArmorTop_NoCover", N_("the chest is bare")),
          ("AND_Bra_NoCover", N_("a bra that leaves the chest bare")),
          ("AND_ArmorBottom", N_("covers groin and butt")),
          ("AND_Underwear", N_("covers groin and butt, not the thighs and the belly; or is worn under a short skirt")),
          ("AND_Thong", N_("covers the groin, not the butt")),
          ("AND_ArmorBottom_NoCover", N_("the groin is bare")),
          ("AND_AssCurtain", N_("the groin is bare, the butt is not")),
          ("AND_Miniskirt", N_("a short skirt: covers groin and butt, and the thighs show below it")),
          ("AND_PelvicFlashRisk", N_("a short skirt, for its front")),
          ("AND_AssFlashRisk", N_("a short skirt, for its back")),
          ("AND_PelvicFlashRiskHigh", N_("a very short skirt, for its front")),
          ("AND_AssFlashRiskHigh", N_("a very short skirt, for its back"))),
    SLA: (("EroticArmor", N_("chest and groin are bare")),
          ("SLA_ArmorHalfNaked", N_("chest, groin or butt is bare")),
          ("SLA_ArmorHalfNakedBikini", N_("covers the chest, not the belly and the butt")),
          ("SLA_ArmorLewdLeotard", N_("a leotard: covers chest, belly and groin, not the butt and the thighs")),
          ("SLA_KillerHeels", N_("shoes with high heels")),
          ("SLA_ThongT", N_("a separate thong")),
          ("SLA_Brabikini", N_("a separate bra")),
          ("SLA_MiniSkirt", N_("a short skirt"))),
    TNG: (("TNG_Revealing", N_("the groin is bare, or open from below under a skirt, on women and men")),
          ("TNG_RevealingOnlyWomen", N_("the same on women, but not on men")),
          ("TNG_RevealingOnlyMen", N_("the same on men, but not on women")),
          ("TNG_Covering", N_("a separate piece that covers the groin under such an outfit"))),
    SOS: (("SOS_Revealing", N_("the groin is bare")),),
    SPH: (("SPH_Revealing_Pubis", N_("the groin is bare, or open from below under a skirt, and no cloth lies where "
                                     "the hair grows; or a separate piece worn there that leaves it so")),
          ("SPH_Revealing_Armpits", N_("the armpits are bare: no sleeves, and no cloth lies where the hair grows; or "
                                       "a separate piece worn on the arms that leaves them so"))),
    CAEKD: (("ExposedNipples", N_("the chest is bare")),
            ("ExposedNavel", N_("the belly is bare")),
            ("ExposedWaist", N_("the waist is bare all around")),
            ("ExposedGenitals", N_("the groin is bare")),
            ("CoveredNipples", N_("a separate piece that covers the chest")),
            ("CoveredNavel", N_("a separate piece that covers the belly")),
            ("CoveredWaist", N_("a separate piece that covers the waist")),
            ("CoveredGenitals", N_("a separate piece that covers the groin"))),
    ORF: (("ORF_Revealing", N_("chest, groin or butt is bare")),
          ("ORF_NearlyNaked", N_("chest and groin are bare, or butt, belly and thighs")),
          ("ORF_Cleavage", N_("covers the chest, but not between the breasts")),
          ("ORF_ShortSkirt", N_("a skirt that leaves the thighs bare"))),
}
# CAEKD's word for a region. Its men's keywords (ExposedNavelM) are not measured, only given by hand.
EXPOSURE = {"chest": "Nipples", "belly": "Navel", "waist": "Waist", "groin": "Genitals"}
_EXPOSURE = re.compile(r"(uw)?(exposed|covered)(nipples|navel|genitals|waist)m?")
# What marks an item as clothes to the mods that read CAEKD: without Exposed keywords it covers everything.
CLOTHES = frozenset(("armorcuirass", "clothingbody", "clothingunderwear"))
# ORF's words about how much an outfit shows. The rest is about color, material and kind.
_CUT = frozenset(("orf_revealing", "orf_nearlynaked", "orf_cleavage", "orf_shortskirt", "orf_ignore"))
# Ours, for skirts that only open from below, and for what only lets hair show: keep ORF from calling
# them revealing (see kid_file). ORF goes by the word in a keyword's name, so these go without it.
OPEN_BELOW, HAIR_ONLY = "slsbPatcher_OpenFromBelow", "slsbPatcher_OnlyHairShows"
TNG_KEYWORDS = (*tng.STATUS, "TNG_Underwear")
SOS_KEYWORDS = ("SOS_Revealing", "SOS_Concealing", "SOS_Underwear")
_TNG = frozenset(name.lower() for name in (*TNG_KEYWORDS, "TNG_Ignored"))
_SOS = frozenset(name.lower() for name in (*SOS_KEYWORDS, "SOS_Genitals"))
PUBIS, ARMPITS = "SPH_Revealing_Pubis", "SPH_Revealing_Armpits"
_SPH = frozenset((PUBIS.lower(), ARMPITS.lower()))
# SPH takes its hair off under whatever is worn in these slots and is not called revealing for that
# place: the body, the pelvis and the slots the hair itself is worn in (the last one, 59, the armpits').
PUBIS_SLOTS, ARMPIT_SLOTS = frozenset((BODY_SLOT, 49, GENITAL_SLOT, 56, 61)), frozenset((BODY_SLOT, 59))
# Of these an item has one: a keyword picked by hand takes the place of the measured one.
ONE_OF = (frozenset(name.lower() for name in tng.STATUS),
          frozenset(("eroticarmor", "sla_armorhalfnaked", "sla_armorhalfnakedbikini", "sla_armorlewdleotard")),
          frozenset(("sos_revealing", "sos_concealing")),
          *(frozenset((f"exposed{part}".lower(), f"covered{part}".lower())) for part in EXPOSURE.values()))
LEOTARD = "sla_armorlewdleotard"
MINISKIRT = "and_miniskirt"
HEELS = frozenset(("sla_killerheels", "sla_bootsheels"))
HEEL = 3.5          # shoes that lift the wearer this much are high heels; trainers do up to about 1
NARROW = 0.1        # a thong covers less of the butt than this; small panties cover little more
CUPS = 0.75         # a bra covers this much of the breasts; a strap across them does not
SHORT = 12          # a skirt that ends further below the crotch than this, in units, reaches the middle of the thighs
VERY_SHORT = 3      # one that ends no lower than this flies up easily
LEGS = 2            # so many units of thigh show skin right under a skirt; under a tunic there are trousers
CACHE_VERSION, CACHE_SIZE = 7, 40000
# What an outfit does with the groin (coverage.groin), in words.
GROIN = {"bare": N_("bare"), "covered": N_("covered"), "skirt": N_("covered, but open from below"),
         "tight": N_("covered, but open from below; male genitals would stick out in front"),
         "lined": N_("covered, also under the skirt")}
SKIRTS = ("skirt", "tight", "lined")


# ------------------------------------------------------------------------------ the load order

class Files:
    """The files the armor page reads, by what the game would load: loose files win over archives,
    higher mods win over lower ones."""

    def __init__(self, inputs: list[Path]):
        self.layers: list[gamedata.Layer] = []  # highest priority first
        self.plugins: dict[str, tuple[Path, str]] = {}   # lower-case name -> (path, mod)
        self.kid: dict[str, tuple[Path, str]] = {}
        self.archives: dict[str, tuple[Path, str]] = {}
        self._meshes: dict[str, list[gamedata.Layer]] = {}  # first folder below meshes -> layers with it
        self._packed: dict[str, bsa.Archive] | None = None
        self.order: list[str] = []
        self._lock = threading.Lock()
        new_place: dict[str, tuple[Path, str]] = {}
        layers = [layer for folder in inputs for layer in gamedata.layers_for_input(folder)]
        for layer in reversed(layers):
            entries = _entries(layer.root)
            if not layer.game and gamedata.OUTPUT_MARKER[0].lower() in entries and gamedata._child(
                    layer.root, *gamedata.OUTPUT_MARKER):
                continue  # an earlier output of slsbPatcher
            self.layers.append(layer)
            for name, entry in entries.items():
                target = (self.plugins if name.endswith((".esp", ".esm", ".esl")) else
                          self.archives if name.endswith(".bsa") else self.kid if _is_kid(name) else None)
                if target is not None:
                    target.setdefault(name, (Path(entry.path), layer.name))
            if KID_FOLDER.lower() in entries:
                for name, entry in _entries(Path(entries[KID_FOLDER.lower()].path)).items():
                    if _is_kid(name):
                        new_place.setdefault(name, (Path(entry.path), layer.name))
            if "meshes" in entries:
                for name in _entries(Path(entries["meshes"].path)):
                    self._meshes.setdefault(name, []).append(layer)
        self.order = _load_order(inputs, set(self.plugins), self.layers)
        dll = next((path for layer in self.layers if (path := _find(layer.root, KID_DLL))), None)
        self.kid_installed, self.kid_version = bool(dll), _version(dll) if dll else ()
        # One place only: KID 5 warns about files in the old one, but no longer once the new one holds any.
        new = self.kid_version >= (5,) if self.kid_version else not self.kid
        self.kid_folder, self.kid, other = (KID_FOLDER, new_place, self.kid) if new else ("", self.kid, new_place)
        self.kid_unread = sorted(path.name for name, (path, _) in other.items() if name not in self.kid)

    def mesh(self, rel: str) -> tuple[Path | bsa.Archive, str] | None:
        """The winning copy of a mesh: a loose file, or the archive that holds it, and its mod."""
        rel = rel.replace("\\", "/").lower().lstrip("/")
        folder = rel.split("/")[1] if rel.count("/") else ""
        for layer in self._meshes.get(folder, ()):
            path = _find(layer.root, rel)
            if path:
                return path, layer.name
        archive = self._archive_files().get(rel)
        return (archive, self.archives[archive.path.name.lower()][1]) if archive else None

    def sources(self, meshes: list[str]) -> list[tuple[Path | bsa.Archive, str]]:
        """Where the meshes of an outfit are: (file or archive, name in it). Missing ones are left out."""
        out = []
        for rel in meshes:
            for name in (rel, _other_weight(rel)):
                found = self.mesh(name)
                if found:
                    out.append((found[0], name))
                    break
        return out

    def folder(self, *names: str) -> dict[str, tuple[Path, str]]:
        """The winning files of one folder, by lower-case name: (path, mod)."""
        out: dict[str, tuple[Path, str]] = {}
        for layer in self.layers:
            place = Path(os.path.join(layer.root, *names)) if os.name == "nt" else gamedata._child(layer.root, *names)
            for name, entry in (_entries(place) if place else {}).items():
                out.setdefault(name, (Path(entry.path), layer.name))
        return out

    def _archive_files(self) -> dict[str, bsa.Archive]:
        with self._lock:
            if self._packed is None:
                self._packed = {}
                active = [name.rsplit(".", 1)[0] for name in self.order]
                rank = {stem: i for i, stem in enumerate(active)}
                found = []
                for name in self.archives:
                    stem = name[:-len(".bsa")]
                    owner = stem if stem in rank else stem.split(" - ")[0]
                    if owner in rank and "textures" not in stem[len(owner):] and "voices" not in stem[len(owner):]:
                        found.append((rank[owner], name))
                for _, name in sorted(found):  # a later plugin's archive wins
                    try:
                        archive = bsa.Archive(self.archives[name][0], "meshes/")
                    except (OSError, ValueError, IndexError, bsa.struct.error):
                        continue
                    self._packed.update(dict.fromkeys(archive.files, archive))
            return self._packed


def _is_kid(name: str) -> bool:
    """Under MO2 the game's Data folder shows an enabled output's own KID file too: not that one."""
    return name.endswith(".ini") and "_kid" in name and name != KID_FILE.lower()


def _version(dll: Path) -> tuple[int, ...]:
    """The file version of a DLL, or nothing if it does not say."""
    try:
        data = dll.read_bytes()
        high, low = struct.unpack_from("<II", data, data.index(b"\xbd\x04\xef\xfe") + 8)
    except (OSError, ValueError, struct.error):
        return ()
    return high >> 16, high & 0xFFFF, low >> 16


def _entries(folder: Path) -> dict[str, os.DirEntry]:
    try:
        with os.scandir(folder) as entries:
            return {entry.name.lower(): entry for entry in entries}
    except OSError:
        return {}


def _find(root: Path, rel: str) -> Path | None:
    if os.name == "nt":  # file names are not case-sensitive
        path = os.path.join(root, rel)
        return Path(path) if os.path.isfile(path) else None
    return gamedata._child(root, *rel.split("/"))


def _read_list(path: Path | None) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if path else []
    except OSError:
        return []
    return [line.strip().lower() for line in lines if line.strip() and not line.startswith("#")]


def _load_order(inputs: list[Path], present: set[str], layers: list[gamedata.Layer]) -> list[str]:
    """The active plugins, lower case, in load order."""
    order, active = [], None
    for folder in inputs:
        found = gamedata.mo2_profile(folder.resolve())
        lists = found[1] if found else None
        local = os.environ.get("LOCALAPPDATA")
        if not lists and local and gamedata.is_game_data(folder):
            lists = Path(local, "Skyrim Special Edition")
        if not lists:
            continue
        listed = _read_list(gamedata._child(lists, "plugins.txt"))
        order += _read_list(gamedata._child(lists, "loadorder.txt")) + [name.lstrip("*") for name in listed]
        active = (active or set()) | {name[1:] for name in listed if name.startswith("*")}
    always = list(BASE_PLUGINS)
    game = next((layer.root.parent for layer in layers if layer.game), None)
    always += _read_list(gamedata._child(game, "Skyrim.ccc")) if game else []
    if active is None:  # no load order to go by: everything that is there, master files first
        order = sorted(present, key=lambda name: (not name.endswith(".esm"), name))
        active = present
    active = active | set(always)
    return [name for name in dict.fromkeys(list(BASE_PLUGINS) + (order or always)) if name in present and name in active]


# ------------------------------------------------------------------------------ scan

@dataclass
class Outfit:
    armor: plugins.Armor
    mod: str
    meshes: list[str]                     # what a woman wears, Data-relative
    mens: list[str] = field(default_factory=list)       # what a man wears
    tags: dict[str, str] = field(default_factory=dict)  # keyword of a family it has already -> where from
    concluded: set[str] = field(default_factory=set)    # those of `tags` a KID file gives for a word in a name or keyword
    measured: Measured | None = None
    note: str = ""                        # why it was not measured
    minor: bool = False                   # named for a child or teenager: gets nothing, whoever asks
    device: bool = False                  # a restraint
    clothes: bool = True                  # has one of the CLOTHES keywords
    genital_slot: bool = False            # takes slot 52 itself, which hides the genitals
    piece: bool = False                   # a separate piece (panties, a bra) that belongs to an outfit
    women: str = ""                       # what it does with a woman's groin, one of GROIN; empty if not measured
    men: str = ""                         # the same for a man's
    whole: str = ""                       # the same for a woman on whom nothing takes slot 52: every part is drawn
    heel: float = 0.0                     # how far shoes lift the wearer
    skirt: coverage.Skirt | None = None   # what hangs between the legs; nothing if not measured
    ube: bool = False                     # made for UBE's races only

    @property
    def key(self) -> str:
        return self.armor.form_id.lower()

    @property
    def name(self) -> str:
        return self.armor.name or self.armor.editor_id or self.armor.form_id

    @property
    def loose(self) -> bool:
        """Worn beside a body outfit, not instead of one."""
        return BODY_SLOT not in self.armor.slots

    @property
    def shares(self) -> dict[str, float] | None:
        """How much of each region it covers. A separate piece draws no body, so there only its cloth counts."""
        return None if not self.measured else self.measured.cloth if self.loose else self.measured.covered

    def tagged(self, family: str) -> bool:
        """Whether that mod has been told about this item. ORF has only when it is about the cut, and
        not by the conclusions its own KID file draws from the keywords of other mods. SPH has no word
        for an item that covers, so only one with both of its keywords has nothing left to be told."""
        if family == SPH:
            return all(self.has(name) for name in _SPH)
        return any(_family(tag) == family and (family != ORF or tag.lower() in _CUT and tag not in self.concluded)
                   for tag in self.tags)

    def has(self, *keywords: str) -> bool:
        return any(tag.lower() in keywords for tag in self.tags)

    @property
    def opens(self) -> tuple[bool, bool]:
        """Whether the groin shows, from the front or under a skirt, on women and on men."""
        return "groin" in self.bare() or self.women in ("bare", "skirt"), self.men in ("bare", "skirt")

    def bare(self) -> list[str]:
        """The regions that show, of the ones that decide."""
        if not self.measured:
            return []
        return [name for name in ("chest", "groin", "butt") if self.open(name)]

    def open(self, *regions: str) -> bool:
        """Whether the outfit leaves all of these regions bare."""
        return bool(self.measured) and all(self.measured.covered[region] < BARE_BELOW for region in regions)

    def in_hair(self, where: str) -> bool:
        """Whether cloth lies on the skin where hair grows, one of coverage.HAIRS: the hair would stick
        out through it."""
        return bool(self.measured) and self.measured.hair.get(where, 0.0) >= IN_HAIR

    @property
    def short(self) -> bool:
        """Covers what a skirt covers, and not the thighs."""
        return self.open("thighs") and not self.open("groin") and not self.open("butt")

    @property
    def mini(self) -> bool:
        """A short skirt: it covers groin and butt, ends on the thighs, and they show there. Not a
        tunic over trousers, and not a long skirt with a slit."""
        return (not self.loose and bool(self.skirt) and 0 < self.skirt.length <= SHORT and self.skirt.legs >= LEGS
                and not self.open("groin") and not self.open("butt"))

    @property
    def leotard(self) -> bool:
        """Covers the front down to the groin and leaves the butt and the legs bare, like a bathing suit.
        Not a skirt with nothing behind, and not a restraint of that cut."""
        return (not self.loose and not self.device and self.women not in SKIRTS and self.open("butt", "thighs")
                and not any(self.open(region) for region in ("chest", "belly", "waist", "groin")))


@dataclass
class Scan:
    inputs: list[Path]
    outfits: list[Outfit]
    keywords: dict[str, str]     # EditorID lower case -> as written, every keyword in the load order
    pieces: list[Outfit] = field(default_factory=list)   # separate pieces worn with outfits that miss AND keywords
    others: list[Outfit] = field(default_factory=list)   # everything else a woman wears
    refs: dict[str, str] = field(default_factory=dict)   # keyword, lower case -> how to name it to KID, if not by EditorID
    homes: set[str] = field(default_factory=set)         # the families that are installed
    open_groin: set[str] = field(default_factory=set)    # plugins with an outfit that TNG is told is revealing
    body: str = ""               # the mod the female body comes from
    ube_body: str = ""           # the same for UBE's, if there is anything to measure on it
    kid_installed: bool = False
    kid_files: int = 0
    kid_path: str = KID_FILE     # where the installed KID looks for the file this page writes
    plugins: int = 0
    problems: list[str] = field(default_factory=list)
    seconds: float = 0.0
    files: Files | None = field(default=None, repr=False)            # for the preview
    figures: dict[bool, coverage.Body] = field(default_factory=dict, repr=False)  # by Outfit.ube

    def has(self, family: str) -> bool:
        return family in self.homes

    def all(self) -> list[Outfit]:
        return self.outfits + self.pieces + self.others

    def offered(self, family: str) -> list[str]:
        """The keywords of a family that somebody may give by hand."""
        only = {TNG: TNG_KEYWORDS, SOS: SOS_KEYWORDS}.get(family)
        if only:
            return [name for name in only if name.lower() in self.keywords]
        return sorted(name for name in self.keywords.values() if _family(name) == family)


def _family(keyword: str) -> str:
    keyword = keyword.lower()
    if keyword.startswith("and_"):
        return AND
    if keyword.startswith("sla_") or keyword == "eroticarmor":
        return SLA
    if keyword.startswith("orf_"):
        return ORF
    if keyword in _SPH:
        return SPH
    return TNG if keyword in _TNG else SOS if keyword in _SOS else CAEKD if _EXPOSURE.fullmatch(keyword) else ""


def scan(inputs: list[Path]) -> Scan:
    started = time.time()
    log.info("Reading plugins...")
    files = Files(inputs)
    records = plugins.load([files.plugins[name][0] for name in files.order])
    found = Scan(list(inputs), [], {n.lower(): n for n in records.keywords.values() if n},
                 kid_installed=files.kid_installed, kid_files=len(files.kid), plugins=len(records.plugins),
                 kid_path=f"{files.kid_folder}/{KID_FILE}".lstrip("/"), problems=list(records.problems), files=files)
    _keyword_records(found, records)
    if files.kid_version and files.kid_unread:
        found.problems.append(_unread(files))
    if not records.armors:
        found.problems.append(_lazy(
            "no plugin with armor in the load order: pick an MO2 profile or the game's Data folder"))
        return found

    log.info("Reading KID files...")
    lines = []
    for name in sorted(files.kid):
        try:
            lines += kid.read_lines(files.kid[name][0], records)
        except OSError as error:
            found.problems.append(_lazy("cannot read KID file %(name)s: %(error)s", name=name, error=error))
    distribution = kid.Distribution(records, lines, lambda keyword: bool(_family(keyword)) or keyword in CLOTHES)
    clothes = set().union(*(distribution.holders.get(keyword, ()) for keyword in CLOTHES))
    told = tng.read(files) if found.has(TNG) else tng.Told()

    worn = []
    for index, armor in enumerate(distribution.armors):
        if not armor.playable:
            continue
        addons, ube = _addons(armor, records)
        meshes = _meshes(addon.female for addon in addons)
        if not meshes:
            continue
        outfit = Outfit(armor, files.plugins.get(armor.key[1], (None, ""))[1], meshes, _meshes(a.male for a in addons),
                        clothes=index in clothes, ube=ube)
        if MINOR.search(f"{armor.name}|{armor.editor_id}"):
            outfit.minor, outfit.note = True, _lazy("named for a child or teenager, never tagged")
        for key in armor.keywords:
            keyword = records.keywords.get(key, "")
            if _family(keyword) and _counts(keyword, key):
                outfit.tags[keyword] = armor.winner
            outfit.device = outfit.device or keyword.lower().startswith(DEVICE_KEYWORDS)
        for keyword, line in distribution.added.get(index, {}).items():
            concluded = all(term.startswith("*") for term in line.filters)
            if concluded and keyword == "orf_shortskirt":
                continue  # KID mostly gets to this one before the AND keywords it is concluded from
            if _family(keyword) and _counts(keyword, line.form):
                name = found.keywords.get(keyword, keyword)
                if concluded and name not in outfit.tags:
                    outfit.concluded.add(name)
                outfit.tags.setdefault(name, line.file)
        outfit.device = outfit.device or bool(DEVICE.search("|".join((armor.name, armor.editor_id, *meshes))))
        outfit.genital_slot = GENITAL_SLOT in armor.slots.union(*(addon.slots for addon in addons))
        about = told.about(armor.key) if not outfit.loose else None
        if about and not outfit.tagged(TNG):
            outfit.tags[about[0]] = about[1]
        worn.append(outfit)
    worn.sort(key=lambda o: (o.armor.plugin.lower(), o.name.lower(), o.armor.key))
    found.outfits = [o for o in worn if not o.loose]
    loose = [o for o in worn if o.loose]

    found.figures = _bodies(found, files, any(o.ube for o in worn))
    if found.figures:
        meter = _Meter(found.figures, files)
        families = [family for family in FAMILIES if found.has(family)]
        meter.measure([o for o in found.outfits if not o.note and not all(o.tagged(family) for family in families)])
        open_to = [o for o in found.outfits if o.measured and not o.genital_slot]
        meter.measure_men([o for o in open_to if found.has(TNG) and not o.tagged(TNG)
                           or found.has(SOS) and not o.tagged(SOS) and "groin" in o.bare()])
        meter.measure_women([o for o in found.outfits if o.measured and "groin" not in o.bare() and (
            found.has(TNG) and not o.tagged(TNG) and not o.genital_slot or found.has(ORF) and not o.tagged(ORF) and o.short
            or found.has(SLA) and not o.tagged(SLA) and o.leotard)])
        meter.measure_skirts([o for o in found.outfits if o.measured and not o.open("groin") and not o.open("butt") and (
            found.has(AND) and not o.tagged(AND) or found.has(SLA) and not o.tagged(SLA) and not o.device)])
        if found.has(SPH):  # what covers with slot 52 taken does so with more of it drawn, too
            meter.measure_whole([o for o in found.outfits if o.measured and "groin" not in o.bare() and not o.in_hair("pubis")
                                 and not o.has(PUBIS.lower()) and o.women not in ("covered", "lined")])
        found.open_groin = {o.armor.key[1] for o in found.outfits if "groin" in o.bare() and tng_keywords(o, found)
                            } if found.has(TNG) else set()
        # AND adds up everything worn. Once a bikini top says it leaves the bottom bare, the panties
        # made for it have to say that they cover it.
        gaps: dict[str, set[str]] = {}
        for outfit in found.outfits:
            if found.has(AND) and not outfit.tagged(AND) and {"chest", "groin"} & set(outfit.bare()):
                gaps.setdefault(outfit.armor.key[1], set()).update({"chest", "groin"} & set(outfit.bare()))
        meter.measure([o for o in loose if not o.note and o.armor.slots - AWAY and (
            o.armor.key[1] in gaps and not o.tagged(AND)
            or found.has(SLA) and not o.tagged(SLA) and not o.device
            or found.has(CAEKD) and not o.tagged(CAEKD) and not o.device
            or found.has(SPH) and _hides_hair(o)
            or o.armor.key[1] in found.open_groin and not o.tagged(TNG))])
        for piece in loose:
            if piece.measured and not piece.tagged(AND) and any(
                    piece.measured.cloth[r] >= BARE_BELOW for r in gaps.get(piece.armor.key[1], ())):
                piece.piece = True
        if found.has(SLA):
            meter.measure_heels([o for o in loose if not o.note and FEET_SLOT in o.armor.slots and not o.device
                                 and not o.has(*HEELS)])
        meter.save()
    found.pieces = [o for o in loose if o.piece]
    found.others = [o for o in loose if not o.piece]
    found.seconds = time.time() - started
    return found


def _hides_hair(outfit: Outfit) -> bool:
    """Whether SPH takes hair off under this item as far as anybody has told it."""
    slots = outfit.armor.slots
    return bool(slots & PUBIS_SLOTS and not outfit.has(PUBIS.lower()) or slots & ARMPIT_SLOTS and not outfit.has(ARMPITS.lower()))


def _unread(files: Files) -> str:
    """KID files in the place the installed KID does not look at: nobody gets their keywords."""
    count = len(files.kid_unread)
    names = ", ".join(files.kid_unread[:5])
    if count > 5:
        names = _lazy("%(names)s and %(count)d more", names=names, count=count - 5)
    folder, data = f"Data/{KID_FOLDER}", _lazy("the Data folder itself")
    here, there = (folder, data) if files.kid_folder else (data, folder)
    advice = (_lazy("Update those mods, or let powerofthree's Config Updater move the files") if files.kid_folder
              else _lazy("Update KID to version 5 or later"))
    return _lazy_n(
        "KID %(version)s only reads files in %(here)s, and %(count)d KID file of other mods is in %(there)s, "
        "so their keywords are missing: %(names)s. %(advice)s, then run slsbPatcher again",
        "KID %(version)s only reads files in %(here)s, and %(count)d KID files of other mods are in %(there)s, "
        "so their keywords are missing: %(names)s. %(advice)s, then run slsbPatcher again",
        count, version=".".join(map(str, files.kid_version)), here=here, there=there, count=count, names=names,
        advice=advice)


def _counts(keyword: str, record: plugins.FormKey | None) -> bool:
    """TNG looks for its own records; a copy of its keyword in an armor mod says nothing to it."""
    return _family(keyword) != TNG or bool(record) and record[1].startswith(HOME[TNG])


def _keyword_records(found: Scan, records: plugins.Records) -> None:
    """Which families are installed, and which record is meant where several share an EditorID: KID
    takes the last one in the load order, and mods that ask for their own never see that one."""
    several: dict[str, list[plugins.FormKey]] = {}
    for key, name in records.keywords.items():
        family = _family(name)
        if family:
            several.setdefault(name.lower(), []).append(key)
            if family in (AND, SLA) or key[1].startswith(HOME[family]):
                found.homes.add(family)
    spelled = {name.lower(): name for name in records.plugins}
    for name, keys in several.items():
        if len(keys) > 1:
            number, plugin = next((key for key in keys if key[1].startswith(HOME[_family(name)])), keys[-1])
            found.refs[name] = f"0x{number:X}~{spelled.get(plugin, plugin)}"


def _addons(armor: plugins.Armor, records: plugins.Records) -> tuple[list[plugins.Addon], bool]:
    """What humans wear for this item, or if it has nothing for them, what UBE's races do; and
    whether it is that. An item with both looks alike on both."""
    source = armor
    for _ in range(4):  # an enchanted copy may leave its looks to its template
        if source.addons or source.template not in records.armors:
            break
        source = records.armors[source.template]
    addons = [records.addons[key] for key in source.addons if key in records.addons]
    humans = [addon for addon in addons if HUMANS & set(addon.races)]
    ube = [] if humans else [addon for addon in addons if any(plugin == UBE for _, plugin in addon.races)]
    return humans or ube, bool(ube)


def _meshes(paths) -> list[str]:
    out = []
    for path in paths:
        rel = "meshes/" + path.replace("\\", "/").lower().strip("/").removeprefix("meshes/")
        if path and not rel.startswith(BODIES) and rel not in out:
            out.append(rel)
    return out


# ------------------------------------------------------------------------------ measuring

def cache_path() -> Path:
    return install.settings_path().with_name("slsbPatcher.armor-cache.json")


def _load_cache(body: str) -> dict:
    try:
        cache = json.loads(cache_path().read_text(encoding="utf-8"))
        if cache.get("version") == CACHE_VERSION and cache.get("body") == body:
            return cache["meshes"]
    except (OSError, ValueError, AttributeError, KeyError):
        pass
    return {}


def _save_cache(body: str, meshes: dict) -> None:
    try:
        path = cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": CACHE_VERSION, "body": body, "meshes": meshes},
                                   separators=(",", ":")), encoding="utf-8")
    except OSError:
        pass


def _bodies(found: Scan, files: Files, ube: bool) -> dict[bool, coverage.Body]:
    """The installed female body, and UBE's if there are outfits for it, by Outfit.ube. If only one
    of them can be used, it stands in for the other: close enough for most outfits."""
    out, there = {}, False
    for own, path in ((False, BODY), (True, UBE_BODY)):
        source = files.mesh(path) if ube or not own else None
        if not source:
            continue
        there = True
        try:
            out[own] = coverage.Body(_read(source[0], path))
        except (OSError, NifError) as error:
            found.problems.append(_lazy("the female body of %(mod)s cannot be used: %(error)s", mod=source[1], error=error))
        else:
            setattr(found, "ube_body" if own else "body", source[1])
    if not there:
        found.problems.append(_lazy("no female body found (%(body)s): nothing can be measured", body=BODY))
    return {own: out.get(own) or out[not own] for own in (False, True)} if out else {}


class _Meter:
    """Measures outfits; the same meshes only once, and the ones an earlier run measured not at all."""

    def __init__(self, bodies: dict[bool, coverage.Body], files: Files):
        self.bodies, self.files = bodies, files
        self.cache, self.fresh = _load_cache(bodies[False].identity), {}

    def save(self) -> None:
        """Keep the earlier measurements too: another profile, or a KID file taken out, needs them again."""
        merged = self.cache | self.fresh
        if merged != self.cache:
            _save_cache(self.bodies[False].identity, merged if len(merged) < CACHE_SIZE else self.fresh)

    def measure(self, outfits: list[Outfit]) -> None:
        """How much of a woman each outfit covers."""
        def lost(wearing):
            for outfit in wearing:
                outfit.note = _lazy("its mesh is not in the load order")

        self._run("", [(o, o.meshes) for o in outfits], _measure_one, _apply, lost)

    def measure_men(self, outfits: list[Outfit]) -> None:
        def apply(wearing, result):
            for outfit in wearing:
                outfit.men = result if result in GROIN else ""  # anything else says why it cannot be measured

        self._run("man:", [(o, o.mens) for o in outfits if o.mens], _measure_man, apply)

    def measure_women(self, outfits: list[Outfit]) -> None:
        """The groin from below, of outfits that cover it from the front."""
        def apply(wearing, result):
            for outfit in wearing:
                outfit.women = result if result in GROIN else ""

        self._run("woman:", [(o, o.meshes) for o in outfits], _measure_woman, apply)

    def measure_whole(self, outfits: list[Outfit]) -> None:
        """The same on a woman without genitals in slot 52: she wears what the outfit has for that slot."""
        def apply(wearing, result):
            for outfit in wearing:
                outfit.whole = result if result in GROIN else ""

        self._run("whole:", [(o, o.meshes) for o in outfits], _measure_whole, apply)

    def measure_skirts(self, outfits: list[Outfit]) -> None:
        """What hangs below the crotch, of outfits that cover groin and butt."""
        def apply(wearing, result):
            for outfit in wearing:
                outfit.skirt = None if isinstance(result, str) else coverage.Skirt(*result)

        self._run("skirt:", [(o, o.meshes) for o in outfits], _measure_skirt, apply)

    def measure_heels(self, shoes: list[Outfit]) -> None:
        def apply(wearing, height):
            for outfit in wearing:
                outfit.heel = 0.0 if isinstance(height, str) else height

        self._run("heel:", [(o, o.meshes) for o in shoes], _measure_heel, apply)

    def _run(self, kind: str, outfits: list[tuple[Outfit, list[str]]], work, apply, lost=lambda wearing: None) -> None:
        """Do `work` on every set of meshes once, and `apply` its result to the outfits made of them."""
        jobs: dict[tuple[bool, tuple[str, ...]], list[Outfit]] = {}
        for outfit, meshes in outfits:
            jobs.setdefault((outfit.ube, tuple(meshes)), []).append(outfit)
        waiting = []
        for (ube, meshes), wearing in jobs.items():
            sources = self.files.sources(meshes)
            if not sources:
                lost(wearing)
                continue
            # The cache belongs to the other body, so what was measured on UBE's says so.
            identity = (f"ube {self.bodies[ube].identity}:" if ube else "") + kind + "|".join(
                _identity(*source) for source in sources)
            if identity in self.cache:
                self.fresh[identity] = self.cache[identity]
                apply(wearing, self.cache[identity])
            else:
                waiting.append((identity, sources, wearing, self.bodies[ube]))
        if not waiting:
            return
        started = shown = time.time()
        log.info("Measuring %d meshes. Later starts only measure what changed.", len(waiting))
        with ThreadPoolExecutor(max(2, min(8, (os.cpu_count() or 4) - 2))) as pool:
            results = pool.map(lambda job: _try(work, job[3], job[1]), waiting)
            for done, ((identity, _, wearing, _), result) in enumerate(zip(waiting, results), 1):
                self.fresh[identity] = result
                apply(wearing, result)
                if time.time() - shown > 2:
                    shown = time.time()
                    left = (shown - started) / done * (len(waiting) - done)
                    log.info("Measured %d of %d meshes, about %d s left", done, len(waiting), left + 1)


def _other_weight(rel: str) -> str:
    return rel[:-len("_1.nif")] + "_0.nif" if rel.endswith("_1.nif") else rel


def _identity(source: Path | bsa.Archive, rel: str) -> str:
    path = source.path if isinstance(source, bsa.Archive) else source
    stat = path.stat()
    return f"{path}{'>' + rel if isinstance(source, bsa.Archive) else ''}*{stat.st_size}*{int(stat.st_mtime)}"


def _read(source: Path | bsa.Archive, rel: str) -> bytes:
    return source.read(rel) if isinstance(source, bsa.Archive) else source.read_bytes()


def _measure_one(body: coverage.Body, meshes: list[bytes]) -> list:
    """[cloth shares, covered shares, draws skin, cloth in the hair]"""
    m = coverage.measure(body, meshes)
    return [[m.cloth[r] for r in coverage.REGIONS], [m.covered[r] for r in coverage.REGIONS], m.skin,
            [m.hair[name] for name in coverage.HAIRS]]


def _measure_man(body: coverage.Body, meshes: list[bytes]) -> str:
    return coverage.groin(body, meshes, man=True)


def _measure_woman(body: coverage.Body, meshes: list[bytes]) -> str:
    return coverage.groin(body, meshes, man=False)


def _measure_whole(body: coverage.Body, meshes: list[bytes]) -> str:
    return coverage.groin(body, meshes, man=False, taken=0)


def _measure_skirt(body: coverage.Body, meshes: list[bytes]) -> list:
    """[length, units of bare thigh, lined]"""
    found = coverage.skirt(body, meshes)
    return [found.length, found.legs, found.lined]


def _measure_heel(_body, meshes: list[bytes]) -> float:
    return max(Nif(mesh).heel() for mesh in meshes)


_ODD = "cannot be measured, "  # how _try's own reason starts, also when it comes back from the cache


def _try(work, body: coverage.Body, sources: list[tuple[Path | bsa.Archive, str]]) -> list | float | str:
    """What `work` finds, or why it cannot. Goes into the cache."""
    try:
        return work(body, [_read(source, rel) for source, rel in sources])
    except (OSError, NifError) as error:
        return str(error)
    except Exception as error:  # one odd mesh must not end the whole scan
        return f"{_ODD}{type(error).__name__}: {error}"


def _note(result: str) -> str:
    """Why a mesh was not measured, as _try said it. The cache holds plain English."""
    if result.startswith(_ODD):
        return _lazy("cannot be measured, %(error)s", error=result[len(_ODD):])
    return result  # the words of the file or mesh reader


def _apply(outfits: list[Outfit], result: list | str) -> None:
    for outfit in outfits:
        if isinstance(result, str):
            outfit.note = _note(result)
        else:
            outfit.measured = Measured(dict(zip(coverage.REGIONS, result[0])), dict(zip(coverage.REGIONS, result[1])),
                                       result[2], dict(zip(coverage.HAIRS, result[3])))


def picture(outfit: Outfit, found: Scan) -> preview.Picture | str:
    """The outfit for the Preview tab, or why there is nothing to show."""
    if outfit.note:
        return _fmt("No preview: %(note)s.", note=outfit.note)
    if not found.figures or not found.files:
        return _("No preview: no female body was found to put it on.")
    sources = found.files.sources(outfit.meshes)
    if not sources:
        return _("No preview: its mesh is not in the load order.")
    try:
        return preview.make(found.figures[outfit.ube], [_read(*source) for source in sources], outfit.loose)
    except (OSError, NifError) as error:
        return _fmt("No preview: %(error)s.", error=error)


# ------------------------------------------------------------------------------ deciding

@dataclass
class Options:
    inputs: list[Path]
    out: Path
    withheld: list[str] = field(default_factory=list)      # keywords of MEASURED that are not given out
    by_hand: dict[str, dict[str, bool]] = field(default_factory=dict)  # 0x800~plugin.esp -> keyword -> give it or not
    skip_outfits: list[str] = field(default_factory=list)  # 0x800~plugin.esp, lower case
    skip_plugins: list[str] = field(default_factory=list)  # plugin names, lower case
    zip: bool = False
    dry_run: bool = False


@dataclass
class Decision:
    outfit: Outfit
    keywords: list[str]  # as the load order spells them


@dataclass
class Outcome:
    options: Options
    decisions: list[Decision] = field(default_factory=list)
    left_alone: list[Outfit] = field(default_factory=list)  # unticked, and would have got keywords
    not_there: list[str] = field(default_factory=list)      # items and keywords picked by hand that the load order lacks
    problems: list[str] = field(default_factory=list)
    written: int = 0
    out: Path | None = None
    summary: list[str] = field(default_factory=list)
    report: list[str] = field(default_factory=list)

    @property
    def code(self) -> int:
        return 1 if self.problems else 0


def _say(message: str, tr, **values) -> str:
    """One display phrase: English for reports, translated with `tr` (_fmt) for the window."""
    if tr is None:
        return message % values if values else message
    return tr(message, **values)


def _word(text: str, tr) -> str:
    """A table entry, a note or a region: as it is for reports, translated for the window."""
    return text if tr is None else i18n.shown(text)


def shows(outfit: Outfit, tr=None) -> str:
    """What was measured, in a few words."""
    if outfit.heel:
        return _say("heels, %(height)g high", tr, height=outfit.heel)
    if not outfit.measured or outfit.note:
        # A piece that no installed mod asks about is left out of the scan: nothing went wrong with it.
        return _word(outfit.note, tr) or (_say("a separate piece, not measured", tr) if outfit.loose else _say("not measured", tr))
    if outfit.loose:
        covers = [region for region in ("chest", "belly", "waist", "groin", "butt") if outfit.shares[region] >= BARE_BELOW]
        return _say("a separate piece", tr) + (_say(", covers %(regions)s", tr, regions=_and(covers, tr)) if covers else "")
    bare = outfit.bare()
    skirt = _say("; a short skirt", tr) if outfit.mini else ""
    if not bare:
        women, men = outfit.opens
        women = women or outfit.whole == "skirt"
        less = [region for region in ("cleavage", "belly", "waist", "thighs", "armpits") if outfit.open(region)]
        return _say("covers chest, groin and butt", tr) + (_say(", not %(regions)s", tr, regions=_and(less, tr)) if less else "") + (
            skirt + _say("; open from below", tr) + ("" if women and men else _say(" on women", tr) if women else _say(" on men", tr))
            if women or men else skirt)
    return (_say("all bare", tr) if len(bare) == 3 else _say("%(regions)s bare", tr, regions=_and(bare, tr))) + skirt


def _and(words: list[str], tr=None) -> str:
    words = [_word(word, tr) for word in words if word]
    if not words:
        return ""
    if len(words) == 1:
        return words[0]
    return _say(", ", tr).join(words[:-1]) + _say(" and ", tr) + words[-1]


def groin_words(outfit: Outfit, tr=None) -> str:
    """What the outfit does with the groin where the shares do not tell, in one or two sentences."""
    women, men = next((state for state in (outfit.women, outfit.whole) if state in ("skirt", "tight")), ""), outfit.men
    if women and women == men:
        return _say("On women and men the groin is %(state)s.", tr, state=_word(GROIN[men], tr))
    people = ((_say("woman", tr), women), (_say("man", tr), men))
    return " ".join(_say("On a %(who)s the groin is %(state)s.", tr, who=who, state=_word(GROIN[what], tr))
                    for who, what in people if what)


def hair_words(outfit: Outfit, tr=None) -> str:
    """Why an item that leaves the pubis or the armpits bare is not called revealing for Skyrim Pubic
    Hair, in a sentence each."""
    if not outfit.measured:
        return ""
    words = (_say("Cloth lies where pubic hair grows.", tr), _say("Cloth lies where armpit hair grows.", tr))
    return " ".join(text for text, where, name, bare in zip(words, coverage.HAIRS, (PUBIS, ARMPITS), _bare_for_hair(outfit))
                    if bare and outfit.in_hair(where) and not outfit.has(name.lower()))


def hidden_hair_words(outfit: Outfit, tr=None, given=()) -> str:
    """Why a piece in one of SPH's slots is not called revealing: it covers the place, as panties and
    a chastity belt do, so the hair belongs under it. A sentence for the pubis, one for the armpits,
    and none for a place whose keyword the piece has or is `given` by hand: there the hair shows."""
    if not outfit.loose or not outfit.measured:
        return ""
    shown = {name.lower() for name in (*outfit.tags, *given)}
    words = (_say("This piece covers the groin, so Skyrim Pubic Hair hides its hair under it.", tr),
             _say("This piece covers the armpits, so Skyrim Pubic Hair hides its hair under it.", tr))
    places = ((PUBIS_SLOTS, "groin", PUBIS), (ARMPIT_SLOTS, "armpits", ARMPITS))
    return " ".join(text for text, (slots, region, name) in zip(words, places)
                    if outfit.armor.slots & slots and outfit.measured.cloth[region] >= BARE_BELOW and name.lower() not in shown)


def slot_words(outfit: Outfit, tr=None) -> str:
    """The slots an item is worn in, each with what it is for: what a mod that goes by slots sees of it."""
    names = [f"{slot} ({_word(SLOT_NAMES[slot], tr)})" for slot in sorted(outfit.armor.slots)]
    if len(names) == 1:
        return _say("slot %(slots)s", tr, slots=names[0])
    return _say("slots %(slots)s", tr, slots=_and(names, tr)) if names else _say("no slot", tr)


def away_words(outfit: Outfit, found: Scan, tr=None) -> str:
    """Why a collar, gloves or flat shoes get nothing: no region that is measured lies under them. Where
    another reason is on record, the note, that one is the answer."""
    slots = outfit.armor.slots
    heels = found.has(SLA) and "sla_killerheels" in found.keywords  # the one keyword such a piece can get
    if not outfit.loose or outfit.note or not slots or slots - AWAY or heels and outfit.heel >= HEEL:
        return ""
    if heels:
        return _say("Worn away from the torso: such a piece gets no keyword, except shoes with high heels.", tr)
    return _say("Worn away from the torso: such a piece gets no keyword.", tr)


def sph_slot_words(outfit: Outfit, tr=None) -> str:
    """Why a piece worn on the body gets no keyword of Skyrim Pubic Hair whatever it leaves bare: SPH
    asks what is worn in the slots of PUBIS_SLOTS and ARMPIT_SLOTS, and in no other."""
    slots = outfit.armor.slots
    if not outfit.loose or outfit.note or outfit.tagged(SPH) or not slots - AWAY or slots & (PUBIS_SLOTS | ARMPIT_SLOTS):
        return ""
    return _say("Skyrim Pubic Hair looks only at slots 32, 49, 52, 56, 59 and 61: this piece never hides its hair.", tr)


def skirt_words(outfit: Outfit, tr=None) -> str:
    """How short a short skirt is, in one sentence."""
    if not outfit.mini:
        return ""
    if outfit.skirt.lined:
        return _say("The skirt ends %(length)d units below the crotch, with something worn under it.", tr,
                    length=outfit.skirt.length)
    return _say("The skirt ends %(length)d units below the crotch, with nothing under it.", tr, length=outfit.skirt.length)


def and_keywords(outfit: Outfit, skirts: bool = False) -> list[str]:
    """AND adds up the keywords of everything worn: what covers each half, or that nothing does.

    An outfit with no AND keyword at all counts as covering everything, so both halves are named.
    `skirts` is whether short skirts are told apart: they cover, but not always.
    """
    if not outfit.measured or outfit.loose and not outfit.piece:
        return []
    cloth = outfit.measured.cloth
    if outfit.piece:
        out = _top(cloth) if cloth["chest"] >= BARE_BELOW else []
        return out + _bottom(cloth) if cloth["groin"] >= BARE_BELOW else out
    covered, bare = outfit.measured.covered, outfit.bare()
    skirt = _skirt(outfit.skirt) if skirts and outfit.mini else []
    if not bare:
        return _top(covered) + skirt if skirt else []
    top = _top(covered)
    if "chest" in bare:  # a bra with an opening is still a bra to AND, one that does not cover
        cups = top == ["AND_Bra"] and covered["breasts"] >= BARE_BELOW
        if len(bare) == 3 and not cups:
            return ["AND_EffectivelyNaked"]
        top = ["AND_Bra_NoCover" if cups else "AND_ArmorTop_NoCover"]
    if "groin" not in bare:
        return top + (skirt or _bottom(covered))
    return top + ["AND_ArmorBottom_NoCover"] + ([] if "butt" in bare else ["AND_AssCurtain"])


def _top(covered: dict[str, float]) -> list[str]:
    """What covers the chest: a bra leaves the belly and the back bare; a cropped top still has a back."""
    return ["AND_Bra" if covered["belly"] < BARE_BELOW and covered["back"] < 0.3 else "AND_ArmorTop"]


def _bottom(covered: dict[str, float]) -> list[str]:
    """What covers the groin: a thong leaves the butt bare, panties the thighs and the belly."""
    if covered["butt"] < BARE_BELOW:
        return ["AND_Thong"]
    return ["AND_Underwear" if covered["thighs"] < 0.3 and covered["belly"] < BARE_BELOW else "AND_ArmorBottom"]


def _skirt(skirt: coverage.Skirt) -> list[str]:
    """A short skirt is a curtain in front and one behind to AND, which shows what is under it now
    and then: the shorter, the more often. A curtain needs to say how often, and what is worn under
    it is underwear."""
    risk = "High" if skirt.length <= VERY_SHORT else ""
    return ["AND_Miniskirt", f"AND_PelvicFlashRisk{risk}", f"AND_AssFlashRisk{risk}"] + (["AND_Underwear"] if skirt.lined else [])


def sla_keywords(outfit: Outfit, leotards: bool = False) -> list[str]:
    """One keyword per outfit: EroticArmor counts as naked, the others as nearly so. Mods that ask for
    several take the first they find, so a leotard is not called half naked beside it. `leotards` is
    whether there is a keyword for them: only Baka's version of SLA has it."""
    if not outfit.measured or outfit.loose:
        return []
    bare = outfit.bare()
    if not bare:
        return []
    if "chest" in bare and "groin" in bare:
        return ["EroticArmor"]
    if "chest" not in bare and "butt" in bare and outfit.measured.covered["belly"] < BARE_BELOW:
        return ["SLA_ArmorHalfNakedBikini"]
    return ["SLA_ArmorLewdLeotard" if leotards and outfit.leotard else "SLA_ArmorHalfNaked"]


def baka_keywords(outfit: Outfit) -> list[str]:
    """The SLA keywords about the kind of clothes, as far as a mesh tells. Not for restraints: other
    mods take off what is tagged as underwear, and a locked belt must stay on."""
    if outfit.device:
        return []
    if not outfit.loose:
        return ["SLA_MiniSkirt"] if outfit.mini and not outfit.tagged(SLA) else []
    out = ["SLA_KillerHeels"] if outfit.heel >= HEEL and not outfit.has(*HEELS) else []
    if outfit.measured and not outfit.tagged(SLA):
        cloth = outfit.measured.cloth
        if cloth["chest"] >= BARE_BELOW and cloth["breasts"] >= CUPS and _top(cloth) == ["AND_Bra"]:
            out.append("SLA_Brabikini")
        if cloth["groin"] >= BARE_BELOW and cloth["butt"] < NARROW:
            out.append("SLA_ThongT")
    return out


def tng_keywords(outfit: Outfit, found: Scan) -> list[str]:
    """TNG hides the genitals it gave to men, and to some women, under every body outfit that is not
    called revealing. On a man that leaves a hole, which a skirt shows as soon as he sits. TNG also
    takes SOS_Revealing for an answer, but only from items without a keyword of its own."""
    if not outfit.measured or outfit.genital_slot or outfit.tagged(TNG) or outfit.has("sos_revealing"):
        return []
    if outfit.loose:  # the panties of a bikini whose top is called revealing
        covers = outfit.armor.key[1] in found.open_groin and outfit.measured.cloth["groin"] >= BARE_BELOW
        return ["TNG_Covering"] if covers else []
    return {(True, True): ["TNG_Revealing"], (True, False): ["TNG_RevealingOnlyWomen"],
            (False, True): ["TNG_RevealingOnlyMen"], (False, False): []}[outfit.opens]


def sos_keywords(outfit: Outfit, tng_says: bool) -> list[str]:
    """SOS has one keyword for both sexes. It would show a man's through the trousers that many of
    these outfits put on him, unless TNG is there and has its own keyword to go by."""
    if not outfit.measured or outfit.loose or outfit.genital_slot or outfit.tagged(SOS):
        return []
    if "groin" not in outfit.bare() or outfit.men in ("covered", "tight") and not tng_says:
        return []
    return ["SOS_Revealing"]


def _bare_for_hair(outfit: Outfit) -> tuple[bool, bool]:
    """Whether a measured item leaves the pubis and the armpits to see, by what it covers of the body."""
    slots = outfit.armor.slots
    if outfit.loose:
        cloth = outfit.measured.cloth
        return (bool(slots & PUBIS_SLOTS) and cloth["groin"] < BARE_BELOW,
                bool(slots & ARMPIT_SLOTS) and cloth["armpits"] < BARE_BELOW)
    return "groin" in outfit.bare() or outfit.whole == "skirt", outfit.open("armpits")


def sph_keywords(outfit: Outfit) -> list[str]:
    """SPH shows its hair only where everything worn in the way is called revealing for that place: an
    outfit that leaves the groin bare, or open under a skirt with nothing worn there, and one without
    sleeves. It has no word for the opposite, so each keyword is given unless the item has that one.
    Of a separate piece only the cloth counts: panties hide, a garter belt in the same slot does not.
    And never where cloth lies in the hair, a strap or a waistband: it would stick out through it."""
    if not outfit.measured:
        return []
    return [name for name, where, bare in zip((PUBIS, ARMPITS), coverage.HAIRS, _bare_for_hair(outfit))
            if bare and not outfit.in_hair(where) and not outfit.has(name.lower())]


def exposure_keywords(outfit: Outfit) -> list[str]:
    """CAEKD, for mods that hide piercings under clothes: clothes cover everything they do not call
    exposed, and whatever is called covered stays hidden. So a body outfit says what it exposes, and a
    piece worn over it, or an outfit that nothing marks as clothes, what it covers."""
    if not outfit.measured or outfit.loose and (outfit.device or JEWELRY.search(
            "|".join((outfit.armor.name, outfit.armor.editor_id, outfit.armor.plugin, *outfit.meshes)))):
        return []
    out = []
    for region, part in EXPOSURE.items():
        covers = outfit.shares[region] >= BARE_BELOW
        if region == "chest" and outfit.loose:
            covers = covers and outfit.shares["breasts"] >= BARE_BELOW
        if covers and (outfit.loose or not outfit.clothes):
            out.append("Covered" + part)
        elif not covers and not outfit.loose:
            out.append("Exposed" + part)
    return out


def orf_keywords(outfit: Outfit) -> list[str]:
    """ORF: what people remark on when they see the outfit, as far as a mesh tells."""
    if not outfit.measured or outfit.loose:
        return []
    out = ["ORF_Revealing"] if outfit.bare() else []
    if outfit.open("chest", "groin") or outfit.open("butt", "belly", "thighs"):
        out.append("ORF_NearlyNaked")
    if outfit.open("cleavage") and not outfit.open("chest"):
        out.append("ORF_Cleavage")
    if outfit.short and outfit.women in SKIRTS:
        out.append("ORF_ShortSkirt")
    return [name for name in out if not outfit.has(name.lower())]


def decide(outfit: Outfit, found: Scan, options: Options) -> list[str]:
    """The keywords this item gets. A family it has any keyword of is left to whoever tagged it, and
    what somebody picked by hand counts for more than what was measured."""
    if outfit.minor:
        return []
    hand = {name.lower(): on for name, on in options.by_hand.get(outfit.key, {}).items()}
    given = [name for name, on in hand.items() if on]
    unwanted = {name for name, on in hand.items() if not on}
    unwanted |= {name for group in ONE_OF if group & set(given) for name in group}
    withheld = {name.lower() for name in options.withheld}
    out = []
    if found.has(AND) and not outfit.tagged(AND):
        out += and_keywords(outfit, MINISKIRT in found.keywords and MINISKIRT not in unwanted | withheld)
    if found.has(SLA) and not outfit.tagged(SLA):
        out += sla_keywords(outfit, LEOTARD in found.keywords and LEOTARD not in unwanted | withheld)
    if found.has(SLA):
        out += baka_keywords(outfit)
    revealing = [name.lower() for name in tng_keywords(outfit, found) if name.lower() not in withheld] if found.has(TNG) else []
    out += revealing
    if found.has(SOS):
        tells_tng = {name.lower() for name in (*outfit.tags, *given) if _family(name) == TNG} | (set(revealing) - unwanted)
        # Without a keyword of its own TNG goes by this one, so somebody's "not revealing" holds here too.
        if "tng_covering" not in tells_tng and (tells_tng or not revealing):
            out += sos_keywords(outfit, bool(tells_tng))
    if found.has(SPH):
        out += sph_keywords(outfit)
    if found.has(CAEKD) and not outfit.tagged(CAEKD):
        out += exposure_keywords(outfit)
    if found.has(ORF) and not outfit.tagged(ORF):
        out += orf_keywords(outfit)
    out = [name for name in out if name.lower() not in unwanted | withheld]
    out += [name for name in given if name not in {n.lower() for n in out} and not outfit.has(name)]
    return [found.keywords[name.lower()] for name in out if name.lower() in found.keywords]


def pick(outfit: Outfit, found: Scan, options: Options, keyword: str, on: bool) -> None:
    """Somebody ticks or unticks a keyword of an item. Changes `options.by_hand`, which holds only
    what differs from the measurement, so an item set back is measured again like the others."""
    hand = {name: value for name, value in options.by_hand.get(outfit.key, {}).items() if name.lower() != keyword.lower()}
    if on:
        for group in ONE_OF:
            if keyword.lower() in group:
                hand = {name: value for name, value in hand.items() if not (value and name.lower() in group)}
    options.by_hand.pop(outfit.key, None)
    measured = set(decide(outfit, found, options))
    options.by_hand[outfit.key] = hand  # with one keyword off, another may have taken its place
    if on != (keyword.lower() in {name.lower() for name in decide(outfit, found, options)}):
        hand[keyword] = on
    if set(decide(outfit, found, options)) == measured:
        del options.by_hand[outfit.key]


def execute(options: Options, found: Scan | None = None) -> Outcome:
    started = time.time()
    fresh = found is None
    found = found or scan(options.inputs)
    outcome = Outcome(options, problems=list(found.problems))
    skip_outfits, skip_plugins = set(options.skip_outfits), set(options.skip_plugins)
    items = found.all()
    if items and options.by_hand:
        named = {name for keywords in options.by_hand.values() for name, on in keywords.items() if on}
        outcome.not_there = sorted(set(options.by_hand) - {outfit.key for outfit in items}) + sorted(
            name for name in named if name.lower() not in found.keywords)
        outcome.problems += [_lazy("%(item)s: %(note)s", item=f"{outfit.name} ({outfit.armor.form_id})", note=outfit.note)
                             for outfit in items if outfit.minor and outfit.key in options.by_hand]
    for outfit in items:
        keywords = decide(outfit, found, options)
        if not keywords:
            continue
        if outfit.key in skip_outfits or outfit.armor.key[1] in skip_plugins:
            outcome.left_alone.append(outfit)
        elif not _filter(outfit):
            outcome.problems.append(_lazy(
                "%(item)s: KID cannot read that plugin name, and the item has no EditorID to use instead",
                item=f"{outfit.name} ({outfit.armor.plugin})"))
        else:
            outcome.decisions.append(Decision(outfit, keywords))
    if outcome.decisions and not found.kid_installed:
        outcome.problems.append(_lazy(
            "Keyword Item Distributor (KID) is not in the load order: without it the file does nothing"))
    if not found.homes and found.outfits:
        outcome.problems.append(_lazy("none of %(families)s is in the load order: there are no keywords to give",
                                      families=f"{', '.join(FAMILIES[:-1])} and {FAMILIES[-1]}"))

    files = {found.kid_path: kid_file(outcome.decisions, found).encode("utf-8")} if outcome.decisions else {}
    if not options.dry_run and (files or engine.read_manifest(options.out).get(engine.SECTIONS[1])):
        outcome.out = engine.write_files(options.out, options.inputs, files, engine.SECTIONS[1])
        outcome.written = len(files)
    outcome.summary = summarize(outcome, found, time.time() - started + (0 if fresh else found.seconds))
    outcome.report = outcome.summary + [""] + _details(outcome, found)
    if outcome.out:
        (outcome.out / gamedata.OUTPUT_MARKER[0] / engine.REPORTS[1]).write_text(
            "\n".join(outcome.report) + "\n", encoding="utf-8")
        if options.zip:
            engine.pack_zip(outcome.out)
    return outcome


# ------------------------------------------------------------------------------ writing and telling

def _filter(outfit: Outfit) -> str:
    """How a KID line names the item. KID splits at , + | ~ and ends a line at ; so a plugin whose
    name has one of them is only reachable through the item's EditorID."""
    if not re.search(r"[,+|~;]", outfit.armor.plugin):
        return outfit.armor.form_id
    return outfit.armor.editor_id if re.fullmatch(r"\w+", outfit.armor.editor_id) else ""


def kid_file(decisions: list[Decision], found: Scan) -> str:
    lines = ["; Keywords for outfits that show skin, measured on their meshes, and the ones picked by hand.",
             f"; slsbPatcher {__version__}, {datetime.now():%Y-%m-%d}.",
             "; Every run writes this file again: put lines of your own into a file of your own."]
    for plugin, items in by_plugin(decisions):
        lines += ["", f"; {plugin}"]
        keywords: dict[str, list[Decision]] = {}
        for decision in items:
            lines.append(f";   {_one_line(decision.outfit.name)}: {shows(decision.outfit)}")
            for keyword in decision.keywords:
                keywords.setdefault(keyword, []).append(decision)
        for keyword, tagged in keywords.items():
            name = found.refs.get(keyword.lower(), keyword)
            if name != keyword:
                lines.append(f"; {keyword}, the record of its own mod: others have copies")
            lines.append(f"Keyword = {name}|Armor|{','.join(_filter(d.outfit) for d in tagged)}")
    # A line for each plugin, here too: none grows with the load order.
    marked = {marker: [f"Keyword = {marker}|Armor|{','.join(_filter(d.outfit) for d in guarded)}"
                       for _, items in by_plugin(decisions) if (guarded := [d for d in items if only(d)])]
              for marker, only in ((OPEN_BELOW, only_from_below), (HAIR_ONLY, only_hair)) if found.has(ORF)}
    marked = {marker: rows for marker, rows in marked.items() if rows}
    if marked:
        revealing = found.refs.get("orf_revealing", "ORF_Revealing")
        lines += ["", f"; {ORF} takes every keyword with Revealing in its name for a revealing outfit, those",
                  "; of TNG and SPH included. These only open from below, or only let hair show, so one keyword",
                  "; keeps the other away."]
        lines += [row for rows in marked.values() for row in rows]
        lines.append(f"ExclusiveGroup = {next(iter(marked))}|{','.join(marked)},{revealing}")
    return "\n".join(lines) + "\n"


def only_from_below(decision: Decision) -> bool:
    """Whether the outfit is revealing to TNG alone: nothing of it shows from the front or the back."""
    outfit, given = decision.outfit, {name.lower() for name in decision.keywords}
    return (any(name.startswith("tng_revealing") for name in given) and bool(outfit.measured) and not outfit.bare()
            and outfit.men != "bare" and not outfit.has("orf_revealing")
            and not given & {"orf_revealing", "eroticarmor", "sos_revealing"})


def only_hair(decision: Decision) -> bool:
    """Whether the item is revealing to SPH alone: it lets hair show, and nothing an onlooker would
    remark on. Also a separate piece, which shows no skin of its own."""
    outfit, given = decision.outfit, {name.lower() for name in decision.keywords}
    return (bool(given & _SPH) and bool(outfit.measured) and not outfit.bare() and not outfit.has("orf_revealing")
            and "eroticarmor" not in given and not any("revealing" in name for name in given - _SPH))


def _one_line(text: str) -> str:
    return " ".join(text.split())


def by_plugin(decisions: list[Decision]) -> list[tuple[str, list[Decision]]]:
    groups: dict[str, list[Decision]] = {}
    for decision in decisions:
        groups.setdefault(decision.outfit.armor.plugin, []).append(decision)
    return sorted(groups.items(), key=lambda item: item[0].lower())


def by_keyword(decisions: list[Decision]) -> list[tuple[str, list[Decision]]]:
    groups: dict[str, list[Decision]] = {}
    for decision in decisions:
        for keyword in decision.keywords:
            groups.setdefault(keyword, []).append(decision)
    order = [*FAMILIES, ""]
    return sorted(groups.items(), key=lambda item: (order.index(_family(item[0])), -len(item[1]), item[0]))


def summarize(o: Outcome, found: Scan, seconds: float) -> list[str]:
    plural = engine._plural
    lines = [f"slsbPatcher {__version__}, armor keywords, {datetime.now():%Y-%m-%d %H:%M}", "", "SUMMARY"]
    lines.append(f"  Read {plural(found.plugins, 'plugin')} and {plural(found.kid_files, 'KID file')}: "
                 f"{plural(len(found.outfits), 'outfit')} for the female body slot.")
    if found.body or found.ube_body:
        lines.append(f"  Measured on the body of {found.body or found.ube_body}"
                     + (f", and outfits only for UBE on that of {found.ube_body}." if found.body and found.ube_body else "."))
    withheld = {name.lower() for name in o.options.withheld}
    for family in FAMILIES:
        if not found.has(family):
            lines.append(f"  {family} is not in the load order, so none of its keywords are written.")
            continue
        off = [name for name, _ in MEASURED[family] if name.lower() in withheld]
        if len(off) == len(MEASURED[family]):
            lines.append(f"  {family}: turned off in the options.")
        else:
            tagged = sum(outfit.tagged(family) for outfit in found.outfits)
            lines.append(f"  {family}: {plural(tagged, 'outfit')} tagged already and left as they are."
                         + (f" Not given out: {', '.join(off)}." if off else ""))
    if o.decisions:
        outfits = [d for d in o.decisions if not d.outfit.loose]
        pieces = len(o.decisions) - len(outfits)
        verb = "Would tag" if o.options.dry_run else "Tagged"
        lines.append(f"  {verb} {plural(len(outfits), 'outfit')}"
                     + (f" and {plural(pieces, 'separate piece')}" if pieces else "")
                     + f", from {plural(len(by_plugin(o.decisions)), 'plugin')}:")
        lines += [f"      {keyword}: {len(items)}" for keyword, items in by_keyword(o.decisions)]
    elif found.outfits:
        lines.append("  Nothing to tag: every outfit that shows skin has its keywords.")
    by_hand = sum(d.outfit.key in o.options.by_hand for d in o.decisions)
    if by_hand:
        lines.append(f"  With keywords set by hand: {plural(by_hand, 'item')}.")
    if o.not_there:
        lines.append(f"  Set by hand, but not in this load order: {', '.join(o.not_there[:5])}"
                     + (f" and {len(o.not_there) - 5} more" if len(o.not_there) > 5 else ""))
    if o.left_alone:
        lines.append(f"  Left alone (unticked): {plural(len(o.left_alone), 'item')}.")
    unmeasured = not_measured(found)
    if unmeasured:
        lines.append(f"  Not measured: {plural(sum(map(len, unmeasured.values())), 'outfit')} (listed in the details).")
    if o.problems:
        lines.append(f"  {plural(len(o.problems), 'problem')}, listed at the end.")
    if o.options.dry_run:
        lines.append("  Preview only: nothing was written.")
    elif o.out and o.written:
        lines.append(f"  Wrote {found.kid_path} to {o.out}")
        lines.append("  Enable that mod. KID gives out the keywords when the game starts; a save needs nothing.")
        if o.options.zip:
            lines.append(f"  Packed {engine.zip_path(o.out)}")
    elif o.out:
        lines.append(f"  Removed the earlier {KID_FILE} from {o.out}")
    else:
        lines.append("  Nothing to write.")
    lines.append(f"  ({seconds:.1f} s)")
    return lines


def not_measured(found: Scan) -> dict[str, list[Outfit]]:
    out: dict[str, list[Outfit]] = {}
    for outfit in found.outfits:
        if outfit.note:
            out.setdefault(outfit.note, []).append(outfit)
    return out


def _details(o: Outcome, found: Scan) -> list[str]:
    lines = ["DETAILS", "", f"Inputs: {', '.join(str(p) for p in o.options.inputs)}"]
    for plugin, items in by_plugin(o.decisions):
        lines += ["", plugin]
        for d in items:
            shares = d.outfit.shares
            lines.append(f"  {_one_line(d.outfit.name)} ({d.outfit.armor.form_id}): {', '.join(d.keywords)}"
                         + (" (set by hand)" if d.outfit.key in o.options.by_hand else ""))
            if shares:
                lines.append("      " + ", ".join(f"{name} {shares[name]:.0%}" for name in coverage.REGIONS) + " covered")
            if d.outfit.heel:
                lines.append(f"      {shows(d.outfit)}")
            if groin_words(d.outfit):
                lines.append(f"      {groin_words(d.outfit)}")
            if found.has(SPH) and hair_words(d.outfit):
                lines.append(f"      {hair_words(d.outfit)}")
            if skirt_words(d.outfit):
                lines.append(f"      {skirt_words(d.outfit)}")
            if d.outfit.tags:
                lines.append(f"      has {', '.join(sorted(d.outfit.tags))}")
    if o.left_alone:
        lines += ["", "Left alone (unticked):"]
        lines += [f"  {_one_line(outfit.name)} ({outfit.armor.form_id})" for outfit in o.left_alone]
    unmeasured = not_measured(found)
    if unmeasured:
        lines += ["", "Not measured, so not tagged:"]
        for note, outfits in sorted(unmeasured.items()):
            lines.append(f"  {note}: {len(outfits)}")
            lines += [f"      {_one_line(outfit.name)} ({outfit.armor.form_id})" for outfit in outfits[:engine.MAX_NAMES]]
            if len(outfits) > engine.MAX_NAMES:
                lines.append(f"      ... and {len(outfits) - engine.MAX_NAMES} more")
    if o.problems:
        lines += ["", "Problems:"] + [f"  {p}" for p in o.problems]
    return lines
