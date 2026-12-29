"""Offline tests of the armor page, on a made-up load order: plugins, a KID file, an archive and
meshes, all built here. Run: py -m unittest discover tests"""
import gc
import json
import os
import shutil
import struct
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from slsbpatcher import armor, bsa, coverage, engine, i18n, install, kid, nif, plugins, preview

BODY_TEXTURE = r"textures\actors\character\female\femalebody_1.dds"


# ------------------------------------------------------------------------------ building files

def torso():
    """A plain figure with a chest, standing where Skyrim's female body stands: positions, triangles, normals."""
    around, up = 90, 110
    angle, z = np.meshgrid(np.linspace(0, 2 * np.pi, around, endpoint=False), np.linspace(40, 106, up))
    x, y, z = 10 * np.cos(angle).ravel(), 7 * np.sin(angle).ravel(), z.ravel()
    for side in (-5, 5):
        y = y + np.where(y > 0, 4 * np.exp(-((x - side) ** 2 + (z - 97) ** 2) / 8), 0)
    a = np.arange(around * (up - 1)).reshape(up - 1, around)
    b = np.roll(a, -1, axis=1)
    triangles = np.concatenate([np.stack((a, b, b + around), -1).reshape(-1, 3),
                                np.stack((a, b + around, a + around), -1).reshape(-1, 3)])
    positions = np.stack((x, y, z), -1).astype(np.float32)
    return positions, triangles, coverage._normals(positions, triangles)


POSITIONS, TRIANGLES, NORMALS = torso()


def cloth(where):
    """The part of the figure's surface where `where(x, y, z)`, a little outside the skin."""
    keep = where(*POSITIONS.T)[TRIANGLES].all(axis=1)
    return POSITIONS + 0.5 * NORMALS, TRIANGLES[keep]


CHEST = cloth(lambda x, y, z: (y > 0) & (z > 89) & (z < 104))
FRONT = cloth(lambda x, y, z: (y > 0) & (z > 50) & (z < 66))
EVERYTHING = cloth(lambda x, y, z: z > 0)
STRAP = cloth(lambda x, y, z: (z > 82) & (z < 84))
SKIRT = POSITIONS * np.array((1.8, 2.2, 1), np.float32), EVERYTHING[1]  # stands off the figure all around
SQUARE = np.array([(-12, -12, 0), (12, -12, 0), (12, 12, 0), (-12, 12, 0)], np.float32), np.array([(0, 1, 2), (0, 2, 3)])
BRIEFS = SQUARE[0] + np.array((0, 0, 58), np.float32), SQUARE[1]  # closes the skirt from below
SHORT = SKIRT[0], cloth(lambda x, y, z: z > 54)[1]                 # a dress with a skirt above the knee
LOW_CUT = cloth(lambda x, y, z: (y > 0) & (z > 89) & (z < 104) & (abs(x) > 3))
SUIT = cloth(lambda x, y, z: (z < 104) & ((z > 76) | (y > 0) & (z > 62) | (y > 0) & (abs(x) < 3) & (z > 50)))
FLAP = SKIRT[0], cloth(lambda x, y, z: (y > 0) & (abs(x) < 2) & (z > 50) & (z < 70))[1]  # hangs in front of the groin
# A skirt that ends just below the crotch, over panties: a strip in front and a piece between the legs.
MICRO = ((SKIRT[0], cloth(lambda x, y, z: z > 60)[1]), cloth(lambda x, y, z: (y > 0) & (abs(x) < 2) & (z > 50) & (z < 66)),
         (SQUARE[0] + np.array((0, 0, 60.5), np.float32), SQUARE[1]))


def make_nif(shapes, bone="NPC Spine", heel=None) -> bytes:
    """A Special Edition mesh. shapes: [(name, positions, triangles, shader type, texture, alpha)], and
    after these, if it names one, the body slot the shape is marked for
    heel: how far shoes lift the wearer; a number or, as text, the JSON some mods write."""
    strings, blocks = [bone], []

    def add(kind, data):
        blocks.append((kind, data))
        return len(blocks) - 1

    node = add("NiNode", struct.pack("<i", 0))
    if isinstance(heel, str):
        strings += ["SDTA", heel]
        add("NiStringExtraData", struct.pack("<2i", 1, 2))
    elif heel is not None:
        strings.append("HH_OFFSET")
        add("NiFloatExtraData", struct.pack("<if", 1, heel))
    for name, positions, triangles, kind, texture, alpha, *slot in shapes:
        strings.append(name)
        used = np.unique(triangles)  # as an outfit tool would save it: no vertex without a face
        place = np.zeros(len(positions), int)
        place[used] = np.arange(len(used))
        positions, triangles = positions[used], place[triangles]
        vertex = np.zeros(len(positions), np.dtype([("at", "<f4", 4), ("weight", "<f2", 4), ("bone", "u1", 4)]))
        vertex["at"][:, :3], vertex["weight"][:, 0] = positions, 1
        bind = struct.pack("<13f", *np.eye(3).ravel(), 0, 0, 0, 1)
        skin_data = add("NiSkinData", bind + struct.pack("<IB", 1, 0) + bind + bytes(16) + struct.pack("<H", 0))
        layout = nif.HAS_SKIN << 44 | 4 << 28
        partition = add("NiSkinPartition", struct.pack("<3IQ", 1, vertex.nbytes, vertex.itemsize, layout)
                        + vertex.tobytes() + struct.pack("<5HH4B", len(positions), len(triangles), 1, 0, 4, 0, 0, 0, 0, 0)
                        + bytes(10) + triangles.astype("<u2").tobytes())
        skin = add("BSDismemberSkinInstance" if slot else "NiSkinInstance", struct.pack(
            "<3iIi", skin_data, partition, node, 1, node) + b"".join(struct.pack("<IHH", 1, 257, s) for s in slot))
        path = texture.encode()
        textures = add("BSShaderTextureSet", struct.pack("<iI", 1, len(path)) + path)
        shader = add("BSLightingShaderProperty", struct.pack("<IiIi", kind, -1, 0, -1) + bytes(24)
                     + struct.pack("<i", textures) + bytes(20) + struct.pack("<f", alpha))
        blend = add("NiAlphaProperty", struct.pack("<iIiHB", -1, 0, -1, 1, 0)) if alpha < 1 else -1
        add("BSTriShape", struct.pack("<iIiI", len(strings) - 1, 0, -1, 0) + bytes(56 + 16)
            + struct.pack("<3i", skin, shader, blend))
    types = sorted({kind for kind, _ in blocks})
    out = b"Gamebryo File Format, Version 20.2.0.7\n" + bytes(9) + struct.pack("<II", len(blocks), 100) + bytes(3)
    out += struct.pack("<H", len(types)) + b"".join(struct.pack("<I", len(t)) + t.encode() for t in types)
    out += b"".join(struct.pack("<H", types.index(kind)) for kind, _ in blocks)
    out += b"".join(struct.pack("<I", len(data)) for _, data in blocks)
    out += struct.pack("<II", len(strings), 64) + b"".join(struct.pack("<I", len(s)) + s.encode() for s in strings)
    return out + bytes(4) + b"".join(data for _, data in blocks)


SKIN = ("Body", POSITIONS, TRIANGLES, nif.SKIN_TINT, BODY_TEXTURE, 1.0)


def tubes(wide: float, deep: float, top: float = 66):
    """Two legs, or what is worn on them: one mesh part each, from knee height up to `top`."""
    around, up = np.meshgrid(np.linspace(0, 2 * np.pi, 40, endpoint=False), np.linspace(40, top, 40))
    a = np.arange(40 * 39).reshape(39, 40)
    b = np.roll(a, -1, axis=1)
    faces = np.concatenate([np.stack((a, b, b + 40), -1).reshape(-1, 3), np.stack((a, b + 40, a + 40), -1).reshape(-1, 3)])
    return [(np.stack((middle + wide * np.cos(around), deep * np.sin(around), up), -1).reshape(-1, 3).astype(np.float32), faces)
            for middle in (-5.6, 5.6)]


def legged():
    """The figure with two thighs that nearly touch under a flat crotch: its skin, and the crotch."""
    parts = [(np.where(POSITIONS[:, 2:] < 65, POSITIONS * (1, 1, 0) + (0, 0, 65), POSITIONS), TRIANGLES), *tubes(4.3, 5)]
    x, y = np.meshgrid(np.linspace(-6, 6, 25), np.linspace(-5, 5, 21))
    a = np.arange(21 * 25).reshape(21, 25)[:-1, :-1]
    floor = np.stack((x, y, np.full(x.shape, 65)), -1).reshape(-1, 3), np.concatenate([  # looks down
        np.stack((a, a + 25, a + 1), -1).reshape(-1, 3), np.stack((a + 1, a + 25, a + 26), -1).reshape(-1, 3)])
    parts.append(floor)
    starts = np.cumsum([0, *(len(p) for p, _ in parts)])
    skin = ("Body", np.concatenate([p for p, _ in parts]).astype(np.float32),
            np.concatenate([t + start for (_, t), start in zip(parts, starts)]), nif.SKIN_TINT, BODY_TEXTURE, 1.0)
    return skin, floor


def arms(wide: float):
    """Two arms, or the sleeves on them: one mesh part each, from the shoulder down and outwards, half
    way between hanging and stretched out, as in the skeleton's rest pose."""
    around, along = np.meshgrid(np.linspace(0, 2 * np.pi, 40, endpoint=False), np.linspace(0, 16, 40))
    a = np.arange(40 * 39).reshape(39, 40)
    b = np.roll(a, -1, axis=1)
    faces = np.concatenate([np.stack((a, b, b + 40), -1).reshape(-1, 3), np.stack((a, b + 40, a + 40), -1).reshape(-1, 3)])
    out, up = 10 + (along + wide * np.cos(around)) * 0.707, 105.5 - (along - wide * np.cos(around)) * 0.707
    return [(np.stack((side * out, wide * np.sin(around) - 2, up), -1).reshape(-1, 3).astype(np.float32), faces)
            for side in (-1, 1)]


def armed():
    """The figure with two arms: its skin. Under each arm the side of the chest is its armpit."""
    parts = [(POSITIONS, TRIANGLES), *arms(2.5)]
    starts = np.cumsum([0, *(len(p) for p, _ in parts)])
    return ("Body", np.concatenate([p for p, _ in parts]).astype(np.float32),
            np.concatenate([t + start for (_, t), start in zip(parts, starts)]), nif.SKIN_TINT, BODY_TEXTURE, 1.0)


ARMED, SLEEVES = armed(), arms(3.0)
TANK_TOP = cloth(lambda x, y, z: (z < 93) | (abs(x) < 7))  # covers everything but the shoulders, with wide armholes
HIP_BAND = cloth(lambda x, y, z: (y > 0) & (abs(x) > 1.5) & (z > 56) & (z < 63))  # over the pubis, open in the middle


def dressed(*parts) -> bytes:
    """An outfit on the figure with arms; a part may name the body slot it is marked for."""
    return make_nif([ARMED] + [(f"Cloth{i}", *part[:2], 0, "x.dds", 1.0, *part[2:]) for i, part in enumerate(parts)])


def outfit(*parts, texture=r"textures\clothes\x\x.dds", alpha=1.0) -> bytes:
    return make_nif([SKIN] + [(f"Cloth{i}", *part, 0, texture, alpha) for i, part in enumerate(parts)])


def kilt(briefs: int) -> bytes:
    """A skirt over briefs that are marked for a body slot."""
    return make_nif([SKIN, ("Skirt", *SKIRT, 0, "x.dds", 1.0, 32), ("Briefs", *BRIEFS, 0, "x.dds", 1.0, briefs)])


def sub(kind: str, data: bytes) -> bytes:
    return kind.encode() + struct.pack("<H", len(data)) + data


def text(value: str) -> bytes:
    return value.encode("utf-8") + b"\0"


def make_plugin(masters, records, light=False) -> bytes:
    """records: [(type, form id, subrecord bytes[, compressed])], the form id with its master index."""
    def record(kind, form_id, data, flags=0):
        return kind.encode() + struct.pack("<IIIII", len(data), flags, form_id, 0, 0) + data

    out = record("TES4", 0, sub("HEDR", bytes(12)) + b"".join(sub("MAST", text(m)) + sub("DATA", bytes(8)) for m in masters),
                 plugins.LIGHT if light else 0)
    for kind in dict.fromkeys(r[0] for r in records):
        body = b""
        for _, form_id, data, *packed in (r for r in records if r[0] == kind):
            body += record(kind, form_id, struct.pack("<I", len(data)) + zlib.compress(data), plugins.COMPRESSED) \
                if packed and packed[0] else record(kind, form_id, data)
        out += b"GRUP" + struct.pack("<I", 24 + len(body)) + kind.encode() + bytes(12) + body
    return out


def armo(form_id, name, addon, keywords=(), slots=(32,), editor_id="", packed=False):
    data = sub("EDID", text(editor_id or name.replace(" ", ""))) + sub("FULL", text(name))
    data += sub("BOD2", struct.pack("<II", sum(1 << s - 30 for s in slots), 2))
    if keywords:
        data += sub("KSIZ", struct.pack("<I", len(keywords))) + sub("KWDA", struct.pack(f"<{len(keywords)}I", *keywords))
    return "ARMO", form_id, data + sub("MODL", struct.pack("<I", addon)), packed


def arma(form_id, mesh, race=0x19, man="m.nif"):
    return "ARMA", form_id, sub("BOD2", struct.pack("<II", 4, 2)) + sub("RNAM", struct.pack("<I", race)) \
        + sub("MOD2", text(man)) + sub("MOD3", text(mesh))


def kywd(first, names):
    return [("KYWD", first + i, sub("EDID", text(name))) for i, name in enumerate(names)]


def put(data: Path, rel: str, content) -> None:
    path = data / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def make_bsa(files: dict[str, bytes], version=104, compressed=True) -> bytes:
    """One folder of files. Version 104 packs with zlib."""
    folder = next(iter(files)).rsplit("/", 1)[0]
    names = [path.rsplit("/", 1)[1] for path in files]
    entry = 16 if version == 104 else 24
    block = b"\0".join(n.encode() for n in names) + b"\0"
    name = folder.replace("/", "\\").encode() + b"\0"
    at = 36 + entry + 1 + len(name) + 16 * len(files) + len(block)
    table, data = b"", b""
    for content in files.values():
        raw = struct.pack("<I", len(content)) + zlib.compress(content) if compressed else content
        table += struct.pack("<QII", 0, len(raw), at + len(data))
        data += raw
    head = b"BSA\0" + struct.pack("<8I", version, 36, 3 | (bsa.COMPRESSED if compressed else 0), 1, len(files),
                                  len(name), len(block), 0)
    return head + struct.pack("<QII", 0, len(files), 0) + bytes(entry - 16) + bytes([len(name)]) + name \
        + table + block + data


AND_KEYWORDS = ["AND_ArmorTop", "AND_ArmorBottom", "AND_Bra", "AND_Thong", "AND_Underwear", "AND_EffectivelyNaked",
                "AND_ArmorTop_NoCover", "AND_ArmorBottom_NoCover", "AND_Bra_NoCover", "AND_AssCurtain"]
SLA_KEYWORDS = ["EroticArmor", "SLA_ArmorHalfNaked", "SLA_ArmorHalfNakedBikini"]


def make_load_order(data: Path) -> None:
    def put(rel, content):
        globals()["put"](data, rel, content)

    put(armor.KID_DLL, b"")
    put(armor.BODY, make_nif([SKIN]))
    put("Skyrim.esm", make_plugin([], []))
    put("AND.esp", make_plugin(["Skyrim.esm"], kywd(0x01000800, AND_KEYWORDS), light=True))
    put("SLA.esp", make_plugin(["Skyrim.esm"], kywd(0x01000800, SLA_KEYWORDS)))
    meshes = {"robe": outfit(EVERYTHING), "bikini": outfit(CHEST, FRONT), "strap": outfit(STRAP), "loin": outfit(FRONT),
              "glass": outfit(EVERYTHING, alpha=0.2),
              "apron": outfit(EVERYTHING, texture=r"textures\clothes\blacksmith\f\BlacksmithFemaleBody.dds")}
    for name, content in meshes.items():
        put(f"meshes/x/{name}_1.nif", content)
    put("Outfits.bsa", make_bsa({"meshes/packed/strap_0.nif": meshes["strap"], "meshes/packed/bra_1.nif": outfit(CHEST)}))
    # Masters: Skyrim.esm 00, AND.esp 01, its own records 02.
    addons = {name: 0x02000800 + i for i, name in enumerate([*meshes, "packed", "bra", "gone"])}
    records = [arma(form_id, {"packed": r"packed\strap_1.nif", "bra": r"packed\bra_1.nif"}.get(name, rf"x\{name}_1.nif"))
               for name, form_id in addons.items()]
    records += [
        armo(0x02000900, "Robe", addons["robe"]),
        armo(0x02000901, "Bikini", addons["bikini"], packed=True),
        armo(0x02000902, "Strap", addons["strap"]),
        armo(0x02000903, "Glass Dress", addons["glass"]),
        armo(0x02000904, "Apron", addons["apron"]),
        armo(0x02000905, "Tagged Bikini", addons["bikini"], keywords=[0x01000800]),
        armo(0x02000906, "Tagged Strap", addons["strap"]),  # by the KID file below
        armo(0x02000907, "Teenager Strap", addons["strap"]),
        armo(0x02000908, "Kidnapper Strap", addons["packed"]),
        armo(0x02000909, "Loincloth", addons["loin"]),
        armo(0x0200090A, "Loincloth Bra", addons["bra"], slots=(56,)),
        armo(0x0200090B, "Loincloth Hood", addons["bra"], slots=(31,)),
        armo(0x0200090C, "Lost Dress", addons["gone"]),
        armo(0x0200090D, "Beast Strap", addons["strap"]),
    ]
    records.append(arma(0x02000850, r"x\strap_1.nif", race=0x13740))
    records[-2] = armo(0x0200090D, "Beast Strap", 0x02000850)
    put("Outfits.esp", make_plugin(["Skyrim.esm", "AND.esp"], records))
    put("Unticked.esp", make_plugin(["Outfits.esp"], [armo(0x00000901, "Bikini, unticked", addons["robe"] & 0xFFFFFF)]))
    put("Other_KID.ini", "Keyword = SLA_ArmorHalfNaked|Armor|*Tagged Strap ; by name\n"
                         "Keyword = AND_ArmorTop|Weapon|NONE\nKeyword = AND_ArmorTop|Armor|Tagged Strap,-Outfits.esp\n")


CLOTHING = ["SLA_KillerHeels", "SLA_BootsHeels", "SLA_ThongT", "SLA_Brabikini", "SLA_ArmorLewdLeotard"]
SKIRTS = ["AND_Miniskirt", "AND_PelvicFlashRisk", "AND_AssFlashRisk", "AND_PelvicFlashRiskHigh", "AND_AssFlashRiskHigh"]
SOS_ESM = "Schlongs of Skyrim - Core.esm"
SDTA = '[{"name":"NPC","pos":[0,0,%s]},{"name":"L Toe","pos":[0,9,9]}]'


def make_full_order(data: Path) -> None:
    """A load order with all four mods, and an armor mod with copies of two of their keywords."""
    put(data, armor.KID_DLL, b"")
    put(data, armor.BODY, make_nif([SKIN]))
    put(data, "Skyrim.esm", make_plugin([], []))
    put(data, SOS_ESM, make_plugin(["Skyrim.esm"], kywd(0x010012DB, ["SOS_Revealing", "SOS_Concealing"])))
    put(data, "AND.esp", make_plugin(["Skyrim.esm"], kywd(0x01000800, AND_KEYWORDS + SKIRTS)))
    put(data, "SLA.esp", make_plugin(["Skyrim.esm"], kywd(0x01000800, SLA_KEYWORDS + CLOTHING + [
        "SLA_Collar", "Elegant", "SLA_MiniSkirt"])))
    put(data, "TheNewGentleman.esp", make_plugin(["Skyrim.esm"], kywd(0x01000FFE, [
        "TNG_Covering", "TNG_Revealing", "TNG_RevealingOnlyWomen", "TNG_RevealingOnlyMen", "TNG_ProcessedNPC"])))
    put(data, "Copies.esp", make_plugin(["Skyrim.esm"], kywd(0x01000900, ["TNG_Revealing", "SOS_Revealing"])))

    man = {"bare": outfit(), "trousers": outfit(EVERYTHING), "kilt": kilt(52)}
    meshes = {"robe": outfit(EVERYTHING), "top": outfit(CHEST), "bra": outfit(CHEST), "thong": outfit(FRONT),
              "suit": outfit(SUIT, BRIEFS), "smock": outfit(cloth(lambda x, y, z: (z < 104) & (z > 76)), FLAP),
              "dress": outfit(SHORT), "mini": outfit(*MICRO),
              "heels": make_nif([("S", *STRAP, 0, "x.dds", 1.0)], heel=5.5),
              "sdta": make_nif([("S", *STRAP, 0, "x.dds", 1.0)], heel=SDTA % 4.25),
              "flats": make_nif([("S", *STRAP, 0, "x.dds", 1.0)], heel=1.0)}
    for name, content in {**meshes, **{f"man_{name}": mesh for name, mesh in man.items()}}.items():
        put(data, f"meshes/y/{name}_1.nif", content)
    # Masters: Skyrim.esm 00, TheNewGentleman.esp 01, Copies.esp 02, its own records 03.
    looks = {"robe": ("robe", "trousers"), "top": ("top", "bare"), "topman": ("top", "trousers"), "bra": ("bra", "bare"),
             "thong": ("thong", "bare"), "heels": ("heels", "bare"), "sdta": ("sdta", "bare"), "flats": ("flats", "bare"),
             "kilt": ("robe", "kilt"), "topkilt": ("top", "kilt"), "kilts": ("man_kilt", "kilt"), "skirt": ("man_kilt", "trousers"),
             "suit": ("suit", "trousers"), "smock": ("smock", "trousers"), "dress": ("dress", "trousers"),
             "mini": ("mini", "trousers")}
    addons = {name: 0x03000800 + i for i, name in enumerate(looks)}
    items = [("Robe", "robe", {}), ("Open Dress", "top", {}), ("Open Suit", "topman", {}),
             ("Copied Dress", "top", {"keywords": [0x02000900]}), ("Told Dress", "top", {"keywords": [0x01000FFE]}),
             ("Ini Dress", "top", {}), ("Chosen Dress", "top", {}), ("Own Dress", "top", {"slots": (32, 52)}),
             ("Teen Dress", "top", {}), ("Small Bra", "bra", {"slots": (56,)}), ("Small Thong", "thong", {"slots": (49,)}),
             ("Chastity Belt", "thong", {"slots": (49,)}), ("Pumps", "heels", {"slots": (37,)}),
             ("Pumps too", "sdta", {"slots": (37,)}), ("Flats", "flats", {"slots": (37,)}),
             ("Kilt", "kilt", {}), ("Open Kilt", "topkilt", {}), ("Two Kilts", "kilts", {}), ("Skirt", "skirt", {}),
             ("Bathing Suit", "suit", {}), ("Smock", "smock", {}), ("Leather Harness", "suit", {}),
             ("Told Smock", "smock", {"keywords": [0x01000FFE]}), ("Short Dress", "dress", {}), ("Mini Dress", "mini", {}),
             ("Told Robe", "robe", {"keywords": [0x01000FFE]})]
    records = [arma(addons[name], rf"y\{mesh}_1.nif", man=rf"y\man_{his}_1.nif") for name, (mesh, his) in looks.items()]
    records += [armo(0x03000900 + i, name, addons[look], **more) for i, (name, look, more) in enumerate(items)]
    put(data, "Wardrobe.esp", make_plugin(["Skyrim.esm", "TheNewGentleman.esp", "Copies.esp"], records))
    put(data, "SKSE/Plugins/TNG/Wardrobe_TNG.ini", "[Armor]\nFemaleRevealingRecord = 0x905~Wardrobe.esp\n")
    put(data, "SKSE/Plugins/TheNewGentleman.ini", "[ArmorStatus]\n0x901~Wardrobe.esp = 0\n")
    put(data, "SKSE/Plugins/TheNewGentleman2.ini", "[ArmorStatus]\n0x906~Wardrobe.esp = 0\n[RevealingMod]\nOther.esp = true\n")


CAEKD_ESP = "CAEKD - Clothing & Armor Exposure Keyword Distribution.esp"
ORF_ESP = "Outfit Recognition Framework.esp"
PARTS = ("Nipples", "Navel", "Waist", "Genitals")


def dll(*version) -> bytes:
    """As much of a DLL as it takes to tell its version."""
    return b"MZ" + bytes(40) + struct.pack("<4I", 0xFEEF04BD, 0x10000, version[0] << 16 | version[1], version[2] << 16) + bytes(40)


def make_words_order(data: Path) -> None:
    """A load order with KID 5, CAEKD, ORF and TNG."""
    put(data, armor.KID_DLL, dll(5, 0, 1))
    put(data, armor.BODY, make_nif([SKIN]))
    put(data, "Skyrim.esm", make_plugin([], kywd(0x800, ["ArmorCuirass"])))
    put(data, CAEKD_ESP, make_plugin(["Skyrim.esm"], kywd(0x01000800, [
        word + part + sex for word in ("Exposed", "Covered", "UWExposed") for part in PARTS for sex in ("", "M")])))
    put(data, ORF_ESP, make_plugin(["Skyrim.esm"], kywd(0x01000800, [
        "ORF_Revealing", "ORF_NearlyNaked", "ORF_Cleavage", "ORF_ShortSkirt", "ORF_Black", "ORF_Ignore"])))
    put(data, "TheNewGentleman.esp", make_plugin(["Skyrim.esm"], kywd(0x01000FFE, [
        "TNG_Covering", "TNG_Revealing", "TNG_RevealingOnlyWomen", "TNG_RevealingOnlyMen"])))
    meshes = {"robe": outfit(EVERYTHING), "gown": outfit(SKIRT), "dress": outfit(SHORT), "bikini": outfit(LOW_CUT, FRONT),
              "bra": outfit(CHEST), "bottom": outfit(FRONT), "tunic": outfit(FRONT, CHEST), "top": outfit(LOW_CUT)}
    for name, content in meshes.items():
        put(data, f"meshes/z/{name}_1.nif", content)
    # Masters: Skyrim.esm 00, CAEKD 01, ORF 02, its own records 03.
    addons = {name: 0x03000800 + i for i, name in enumerate(meshes)}
    clothes, piece = {"keywords": [0x800]}, {"slots": (56,)}
    items = [("Robe", "robe", clothes), ("Gown", "gown", clothes), ("Mini", "dress", clothes), ("Bikini", "bikini", clothes),
             ("Leotard", "robe", {}), ("Odd Bikini", "bikini", {}), ("Bra", "bra", piece), ("Panties", "bottom", piece),
             ("Nipple Piercings", "bra", piece), ("Chastity Bra", "bra", piece),
             ("Marked Bikini", "bikini", {"keywords": [0x800, 0x01000800]}),
             ("Black Bikini", "bikini", {"keywords": [0x800, 0x02000804]}),
             ("Told Bikini", "bikini", {"keywords": [0x800, 0x02000802]}), ("Named Bikini", "bikini", clothes),
             ("Kilt, revealing", "gown", clothes)]
    records = [arma(addons[name], rf"z\{name}_1.nif", man=rf"z\{name}_1.nif") for name in meshes]
    records += [armo(0x03000900 + i, name, addons[look], **more) for i, (name, look, more) in enumerate(items)]
    put(data, "Wardrobe.esp", make_plugin(["Skyrim.esm", CAEKD_ESP, ORF_ESP], records))
    put(data, "KeywordItemDistributor/Words_KID.ini", "Keyword = ORF_Revealing|Armor|Named Bikini\n"
                                                      "Keyword = ORF_ShortSkirt|Armor|*Mini\n"
                                                      "Keyword = ORF_Revealing|Armor|*Revealing\n")
    put(data, "Words_KID.ini", "Keyword = ORF_Revealing|Armor|Robe\n")  # the same file, for KID 4
    put(data, "Old_KID.ini", "Keyword = ORF_Revealing|Armor|Robe\n")


SPH_ESP = "SPH - Skyrim Pubic Hair.esp"


def make_hair_order(data: Path) -> None:
    """A load order with SPH and ORF, a body with arms, and an armor mod with a copy of one SPH keyword."""
    put(data, armor.KID_DLL, b"")
    put(data, armor.BODY, make_nif([ARMED]))
    put(data, "Skyrim.esm", make_plugin([], []))
    put(data, SPH_ESP, make_plugin(["Skyrim.esm"], kywd(0x01000800, ["SPH_Revealing_Pubis", "SPH_Revealing_Armpits", "SPH_Hair"])))
    put(data, ORF_ESP, make_plugin(["Skyrim.esm"], kywd(0x01000800, ["ORF_Revealing", "ORF_NearlyNaked", "ORF_Cleavage"])))
    put(data, "Copies.esp", make_plugin(["Skyrim.esm"], kywd(0x01000900, ["SPH_Revealing_Pubis"])))
    piece = make_nif([("S", *STRAP, 0, "x.dds", 1.0)])
    meshes = {"robe": dressed(EVERYTHING, *SLEEVES), "tank": dressed(TANK_TOP), "gown": dressed(SKIRT), "vest": dressed(EVERYTHING),
              "band": make_nif([("S", *HIP_BAND, 0, "x.dds", 1.0)]), "belted": dressed(HIP_BAND),
              "kilt": dressed((*SKIRT, 32), (*BRIEFS, 52), *SLEEVES), "nude": dressed(), "bikini": dressed(CHEST, FRONT),
              "panties": make_nif([("S", *FRONT, 0, "x.dds", 1.0)]), "bra": make_nif([("S", *CHEST, 0, "x.dds", 1.0)]),
              "strap": piece, "bands": make_nif([(f"S{i}", *part, 0, "x.dds", 1.0) for i, part in enumerate(SLEEVES)])}
    for name, content in meshes.items():
        put(data, f"meshes/h/{name}_1.nif", content)
    # Masters: Skyrim.esm 00, SPH 01, its own records 02.
    addons = {name: 0x02000800 + i for i, name in enumerate(meshes)}
    items = [("Robe", "robe", {}), ("Tank Top", "tank", {}), ("Gown", "gown", {}), ("Kilt", "kilt", {}), ("Nude Suit", "nude", {}),
             ("Bikini", "bikini", {}), ("Told Tank Top", "tank", {"keywords": [0x01000801]}),
             ("Half Told Suit", "nude", {"keywords": [0x01000800]}), ("Teen Tank Top", "tank", {}),
             ("Panties", "panties", {"slots": (52,)}), ("Garter Belt", "strap", {"slots": (49,)}), ("Bra", "bra", {"slots": (56,)}),
             ("Arm Bands", "bands", {"slots": (59,)}), ("Bracelet", "strap", {"slots": (59,)}),
             ("Chains", "strap", {"slots": (49, 59)}), ("Scarf", "strap", {"slots": (45,)}),
             ("Named Top", "tank", {}), ("Vest", "vest", {}), ("Hip Chain", "band", {"slots": (49,)}), ("Belted Suit", "belted", {}),
             ("Harness", "strap", {"slots": (58,)})]
    records = [arma(form_id, rf"h\{name}_1.nif") for name, form_id in addons.items()]
    records += [armo(0x02000900 + i, name, addons[look], **more) for i, (name, look, more) in enumerate(items)]
    put(data, "Closet.esp", make_plugin(["Skyrim.esm", SPH_ESP], records))
    put(data, "ORF_KID.ini", "Keyword = ORF_Revealing|Armor|*Revealing\nKeyword = ORF_Revealing|Armor|Named Top\n")


# ------------------------------------------------------------------------------ tests

class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, name: str, content: bytes) -> Path:
        (self.root / name).write_bytes(content)
        return self.root / name

    def test_plugins_light_ids_and_the_last_one_wins(self):
        paths = [self.write("Skyrim.esm", make_plugin([], [])),
                 self.write("L.esp", make_plugin(["Skyrim.esm"], [("KYWD", 0x01000801, sub("EDID", text("AND_Bra")))], light=True)),
                 self.write("A.esp", make_plugin(["Skyrim.esm", "L.esp"], [
                     armo(0x02000800, "Dress", 0x02000801, [0x01000801], (32, 38)), arma(0x02000801, "x.nif")])),
                 self.write("Patch.esp", make_plugin(["A.esp"], [armo(0x00000800, "Dress, new", 0x00000801, packed=True)])),
                 self.write("Broken.esp", b"nothing")]
        records = plugins.load(paths[:3])
        dress = records.armors[(0x800, "a.esp")]
        self.assertEqual((dress.name, dress.form_id, sorted(dress.slots)), ("Dress", "0x800~A.esp", [32, 38]))
        self.assertEqual(dress.keywords, [(0x801, "l.esp")])
        self.assertEqual(records.keywords[(0x801, "l.esp")], "AND_Bra")
        self.assertEqual(records.addons[dress.addons[0]].female, "x.nif")
        self.assertEqual(records.addons[dress.addons[0]].races, [plugins.DEFAULT_RACE])
        records = plugins.load(paths)
        dress = records.armors[(0x800, "a.esp")]
        self.assertEqual((dress.name, dress.winner, dress.keywords), ("Dress, new", "Patch.esp", []))
        self.assertEqual(len(records.problems), 1)
        self.assertIn("Broken.esp", records.problems[0])

    def test_archives(self):
        files = {"meshes/a/one.nif": b"first" * 50, "meshes/a/two.nif": b"second"}
        for version, compressed in ((104, True), (104, False), (105, False)):
            archive = bsa.Archive(self.write("a.bsa", make_bsa(files, version, compressed)), "meshes/")
            self.assertEqual({name: archive.read(name) for name in archive.files}, files)
        self.assertEqual(bsa.Archive(self.root / "a.bsa", "textures/").files, {})

    def test_archives_of_special_edition_are_packed_with_lz4(self):
        import lz4.frame
        with mock.patch.object(zlib, "compress", lz4.frame.compress):
            content = make_bsa({"meshes/a/one.nif": b"first" * 50}, 105)
        self.assertEqual(bsa.Archive(self.write("a.bsa", content)).read("meshes/a/one.nif"), b"first" * 50)

    def test_mesh_skin_cloth_and_see_through(self):
        def look(kind, texture, alpha=1.0):
            [shape] = nif.Nif(make_nif([("S", *STRAP, kind, texture, alpha)])).shapes({})
            return shape.skin, shape.see_through
        self.assertEqual(look(nif.SKIN_TINT, "x.dds"), (True, False))
        self.assertEqual(look(0, BODY_TEXTURE), (True, False))
        self.assertEqual(look(0, r"textures\clothes\blacksmith\f\BlacksmithFemaleBody.dds"), (False, False))
        self.assertEqual(look(0, r"textures\x\tattoo_1.dds"), (False, True))
        self.assertEqual(look(0, "x.dds", 0.2), (False, True))
        self.assertEqual(look(0, "x.dds", 0.9), (False, False))
        with self.assertRaises(nif.NifError):
            nif.Nif(b"not a mesh")

    def test_mesh_is_moved_into_the_bodys_pose(self):
        data = make_nif([("S", *STRAP, 0, "x.dds", 1.0)])
        rest = {"NPC Spine": (np.eye(3), np.array([0, 0, 5.0]))}
        [here], [there] = nif.Nif(data).shapes({}), nif.Nif(data).shapes(rest)
        np.testing.assert_allclose(there.positions - here.positions, np.tile([0, 0, 5.0], (len(here.positions), 1)), atol=1e-3)


class MeasureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = coverage.Body(make_nif([SKIN]))

    def covered(self, *meshes):
        return coverage.measure(self.body, list(meshes)).covered

    def test_coverage(self):
        self.assertGreater(min(self.covered(outfit(EVERYTHING)).values()), 0.95)
        bare = self.covered(outfit(alpha=1.0))
        self.assertEqual(bare.pop("armpits"), 1.0)  # the figure has no arms: nothing to see there
        self.assertLess(max(bare.values()), 0.05)
        bikini = self.covered(outfit(CHEST, FRONT))
        self.assertGreater(min(bikini["chest"], bikini["groin"]), 0.9)
        self.assertLess(max(bikini["butt"], bikini["belly"], bikini["back"]), 0.2)
        self.assertLess(self.covered(outfit(EVERYTHING, alpha=0.2))["chest"], 0.05)

    def test_an_outfit_without_skin_shows_none(self):
        measured = coverage.measure(self.body, [make_nif([("S", *STRAP, 0, "x.dds", 1.0)])])
        self.assertFalse(measured.skin)
        self.assertEqual(set(measured.covered.values()), {1.0})
        self.assertLess(measured.cloth["chest"], 0.05)

    def test_a_mans_groin(self):
        def man(*meshes):
            return coverage.groin(self.body, list(meshes), man=True)
        self.assertEqual(man(outfit()), "bare")
        self.assertEqual(man(outfit(SKIRT)), "skirt")
        self.assertEqual(man(outfit(EVERYTHING)), "covered")
        short = cloth(lambda x, y, z: z > 57)[1]
        self.assertEqual(man(outfit((POSITIONS * np.array((1.1, 1.04, 1), np.float32), short))), "tight")  # no room in front
        self.assertEqual(man(outfit((SKIRT[0], short))), "skirt")
        self.assertEqual(man(make_nif([("Skirt", *SKIRT, 0, "x.dds", 1.0)])), "covered")  # draws no body to look at
        self.assertEqual(man(make_nif([])), "covered")
        self.assertEqual(man(kilt(32)), "covered")
        self.assertEqual(man(kilt(52)), "skirt")  # the genitals, or what hides them, take the place of the briefs

    def test_a_womans_groin(self):
        def woman(*meshes):
            return coverage.groin(self.body, list(meshes), man=False)
        self.assertEqual((woman(outfit()), woman(outfit(SKIRT)), woman(outfit(EVERYTHING))), ("bare", "skirt", "covered"))
        self.assertEqual((woman(kilt(32)), woman(kilt(52))), ("covered", "skirt"))
        # A woman on whom nothing takes slot 52 wears the briefs that are marked for it.
        self.assertEqual([coverage.groin(self.body, [mesh], man=False, taken=0) for mesh in (kilt(52), outfit(SKIRT), outfit())],
                         ["covered", "skirt", "bare"])
        # Looked at from between her legs: just under the lowest part of the body there, not from the thighs.
        legs = np.array([(x, y, 66 + abs(y) / 4 if abs(x) < 2 else 58) for x in (-5, -1, 0, 1, 5) for y in range(-1, 5)], float)
        under = coverage._between_thighs(legs)
        self.assertLess(abs(under[:, 0]).max(), 1.5)
        self.assertEqual((under[:, 2].min(), len(under)), (65.5, 18))

    def test_a_womans_groin_between_thighs_that_nearly_touch(self):
        """The lowest points between her legs are on the thighs, and what fits tightly ends above them."""
        skin, floor = legged()
        body = coverage.Body(make_nif([skin]))
        between = floor[0].astype(np.float32) - np.array((0, 0, 0.5), np.float32), floor[1]
        tight = [cloth(lambda x, y, z: z > 65), between]
        skirt = SKIRT[0], cloth(lambda x, y, z: z > 54)[1]

        def woman(*worn):
            return coverage.groin(body, [make_nif([skin] + [(f"Cloth{i}", *part, 0, "x.dds", 1.0) for i, part in enumerate(worn)])], man=False)
        self.assertEqual((woman(), woman(*tight)), ("bare", "covered"))
        self.assertEqual((woman(skirt), woman(skirt, *tight), woman(skirt, between)), ("skirt", "lined", "lined"))

    def test_skirts(self):
        """A skirt goes around both legs: how far down, and whether the legs show under it."""
        skin, floor = legged()
        body = coverage.Body(make_nif([skin]))

        def worn(*parts):
            return coverage.skirt(body, [make_nif([skin] + [(f"Cloth{i}", *part, 0, "x.dds", 1.0) for i, part in enumerate(parts)])])
        short = SKIRT[0], cloth(lambda x, y, z: z > 54)[1]  # ends 11 below the crotch
        briefs = floor[0].astype(np.float32) - np.array((0, 0, 0.5), np.float32), floor[1]
        self.assertEqual(worn(), coverage.Skirt(0, 0, False))
        self.assertEqual(worn(short), coverage.Skirt(11, 5, False))
        self.assertEqual(worn(short, briefs), coverage.Skirt(11, 5, True))
        self.assertEqual(worn(SKIRT), coverage.Skirt(25, 0, False))  # down to where the figure ends
        # What is worn on each leg does not go across, and hides the leg.
        self.assertEqual(worn(short, *tubes(4.8, 5.5, 50)), coverage.Skirt(11, 4, False))  # stockings
        self.assertEqual(worn(short, *tubes(4.8, 5.5)), coverage.Skirt(11, 0, False))      # leggings
        self.assertEqual(worn(*tubes(4.8, 5.5), cloth(lambda x, y, z: z > 65), briefs), coverage.Skirt(0, 0, True))  # trousers
        # A flap in front and one behind leave the thighs to see; a skirt that is open behind is none.
        self.assertEqual(worn((SKIRT[0], cloth(lambda x, y, z: (abs(x) < 2) & (z > 54))[1])).length, 0)
        self.assertEqual(worn((SKIRT[0], cloth(lambda x, y, z: (y > 0) & (z > 54))[1])).length, 0)
        # A body mesh that ends above the knees is measured as far as it goes.
        self.assertEqual(coverage.skirt(self.body, [outfit(SHORT)]), coverage.Skirt(8, 5, False))

    def test_armpits(self):
        """Half the points under the shoulder, half under the arm: cloth on the skin and sleeves cover them."""
        body = coverage.Body(make_nif([ARMED]))
        self.assertEqual(len(body.rays["armpits"].origins), 3 * coverage.POINTS)
        self.assertEqual(abs(body.rays["armpits"].origins[:, 0]).min() > 8, True)

        def armpits(*parts):
            return coverage.measure(body, [dressed(*parts)]).covered["armpits"]
        self.assertEqual((armpits(), armpits(EVERYTHING, *SLEEVES)), (0.0, 1.0))
        self.assertLess(max(armpits(TANK_TOP), armpits(SKIRT)), 0.05)       # wide armholes; a dress that stands off
        self.assertGreater(armpits(*SLEEVES), coverage.BARE_BELOW)           # sleeves alone
        self.assertLess(armpits(EVERYTHING), coverage.BARE_BELOW)            # cut close around the arm, and no sleeve
        bands = coverage.measure(body, [make_nif([(f"S{i}", *part, 0, "x.dds", 1.0) for i, part in enumerate(SLEEVES)])])
        self.assertGreater(bands.cloth["armpits"], coverage.BARE_BELOW)      # a separate piece: its cloth counts
        # A body without arms is still one: it has no such region, and nothing shows there.
        self.assertNotIn("armpits", self.body.rays)
        self.assertEqual(set(self.body.rays), set(coverage.REGIONS) - coverage.OPTIONAL)
        measured = coverage.measure(self.body, [outfit()])
        self.assertEqual((measured.cloth["armpits"], measured.covered["armpits"]), (1.0, 1.0))

    def test_cloth_in_the_hair(self):
        """Where hair grows only cloth that lies on the skin counts, and less of it than covers a region."""
        body = coverage.Body(make_nif([ARMED]))
        self.assertEqual(list(body.hair), list(coverage.HAIRS))
        self.assertEqual([len(rays.origins) for rays in body.hair.values()], [2 * coverage.POINTS] * 2)
        self.assertEqual([float(np.max(rays.reach)) for rays in body.hair.values()], list(coverage.LONG))
        pubis, hollow = (rays.origins for rays in body.hair.values())
        groin = body.rays["groin"].origins
        self.assertEqual((pubis[:, 2].min() > groin[:, 2].min(), abs(pubis[:, 0]).max() > abs(groin[:, 0]).max()), (True, True))
        self.assertGreater(abs(hollow[:, 0]).min(), 8)

        def hair(*parts):
            return coverage.measure(body, [dressed(*parts)]).hair
        self.assertEqual((hair(), hair(EVERYTHING)["pubis"]), ({"pubis": 0.0, "armpits": 0.0}, 1.0))
        self.assertGreater(hair(EVERYTHING)["armpits"], coverage.BARE_BELOW)  # the chest's half of the hollow; the arm's is free
        self.assertEqual(hair(SKIRT), {"pubis": 0.0, "armpits": 0.0})  # it hides, and stands off the skin
        self.assertGreater(hair(*SLEEVES)["armpits"], coverage.IN_HAIR)  # a sleeve that fits the arm lies on it
        self.assertEqual(hair(TANK_TOP), {"pubis": 1.0, "armpits": 0.0})
        band = coverage.measure(body, [dressed(HIP_BAND)])
        self.assertLess(band.covered["groin"], 0.1)  # it leaves the groin to see, and lies in the hair beside it
        self.assertGreater(band.hair["pubis"], coverage.IN_HAIR)
        self.assertLess(coverage.IN_HAIR, coverage.BARE_BELOW)
        # A body without arms has no such skin: no hair to show there.
        self.assertEqual(list(self.body.hair), ["pubis"])
        self.assertEqual(coverage.measure(self.body, [outfit()]).hair, {"pubis": 0.0, "armpits": 1.0})

    def test_parts_for_a_slot_that_is_taken(self):
        mesh = nif.Nif(kilt(52))
        self.assertEqual([len(s.triangles) > 0 for s in mesh.shapes({})], [True, True, True])
        self.assertEqual([len(s.triangles) > 0 for s in mesh.shapes({}, 52)], [True, True, False])
        self.assertEqual([len(s.triangles) > 0 for s in mesh.shapes({}, 32)], [True, False, True])

    def test_a_mesh_that_is_no_body(self):
        with self.assertRaises(nif.NifError):
            coverage.Body(make_nif([("S", *STRAP, 0, "x.dds", 1.0)]))


class PreviewTests(unittest.TestCase):
    BACK, SKIN = (1, 2, 3), (100, 100, 100)

    @classmethod
    def setUpClass(cls):
        cls.body = coverage.Body(make_nif([SKIN]))

    def draw(self, picture, turn=0, tilt=0):
        """Where the picture shows cloth, skin, green and red dots."""
        pixels = preview.draw(picture, turn, 200, 300, self.BACK, self.SKIN, tilt).astype(int)
        self.assertEqual(pixels.shape, (300, 200, 3))

        def like(color):
            return (pixels == color).all(axis=-1)
        green, red, skin = like(preview.COVERED), like(preview.BARE), like(self.SKIN)
        return ~(green | red | skin | like(self.BACK)), skin, green, red

    def test_the_dots_are_the_measurement(self):
        picture = preview.make(self.body, [outfit(CHEST, FRONT)], False)
        self.assertEqual(picture.look.measured, coverage.measure(self.body, [outfit(CHEST, FRONT)]))
        shares = {name: covered.mean() for name, (_, _, covered) in picture.dots.items()}
        self.assertEqual(set(shares), set(coverage.REGIONS) - coverage.OPTIONAL)  # the figure has no arms
        for name, share in shares.items():
            self.assertAlmostEqual(share, picture.look.measured.covered[name], delta=0.2, msg=name)
        body = coverage.Body(make_nif([ARMED]))
        for parts, covered in (((TANK_TOP,), False), ((EVERYTHING, *SLEEVES), True)):
            dots = preview.make(body, [dressed(*parts)], False).dots["armpits"]
            self.assertEqual((len(dots[0]), set(dots[2])), (coverage.POINTS, {covered}))

    def test_front_and_back(self):
        picture = preview.make(self.body, [outfit(CHEST, FRONT)], False)
        cloth, skin, green, red = self.draw(picture)
        self.assertTrue(min(cloth.sum(), skin.sum(), green.sum(), red.sum()) > 20)
        behind, _, green, red = self.draw(picture, 180)
        self.assertLess(behind.sum(), cloth.sum() / 5)
        self.assertGreater(red.sum(), 20)

    def test_her_left_is_on_the_right(self):
        left = cloth(lambda x, y, z: x < -2)  # the skeleton's left hand is at negative x
        shown = self.draw(preview.make(self.body, [outfit(left)], False))[0]
        self.assertLess(shown[:, :95].sum(), shown[:, 105:].sum() / 10)

    def test_from_above_and_below(self):
        lid = SQUARE[0] + np.array((0, 0, 112), np.float32), SQUARE[1]
        picture = preview.make(self.body, [outfit(lid)], False)
        above, below = self.draw(picture, 0, 90), self.draw(picture, 0, -90)
        self.assertEqual(above[1].sum(), 0)  # the lid hides the figure
        self.assertGreater(min(above[0].sum(), below[1].sum()), 200)
        front = preview.make(self.body, [outfit(FRONT)], False)
        self.assertGreater(np.where(self.draw(front, 0, 60)[0])[0].mean(), np.where(self.draw(front, 0, -60)[0])[0].mean())

    def test_what_the_figure_is_made_of(self):
        extra = ("3BA_Vagina", *STRAP, nif.SKIN_TINT, "x.dds", 1.0)
        plain = preview.make(self.body, [make_nif([SKIN])], False)
        self.assertEqual(len(preview.make(self.body, [make_nif([SKIN, extra])], False).corners), len(plain.corners))
        self.assertLess(plain.corners[..., 1].max(), POSITIONS[:, 1].max() - 0.5)  # rounded off
        # An outfit that draws no skin has none in the picture; a separate piece is shown on the body.
        alone = make_nif([("S", *STRAP, 0, "x.dds", 1.0)])
        self.assertTrue((preview.make(self.body, [alone], False).colors > 0).all())
        self.assertFalse((preview.make(self.body, [alone], True).colors > 0).all())

    def test_nothing_to_draw(self):
        glass = make_nif([("S", *STRAP, 0, "x.dds", 0.2)])
        picture = preview.make(self.body, [glass], False)
        self.assertEqual((len(picture.corners), picture.look.see_through), (0, 1))
        self.assertEqual(self.draw(picture)[0].sum(), 0)

    def test_ppm(self):
        self.assertEqual(preview.ppm(np.zeros((2, 3, 3), np.uint8)), b"P6 3 2 255\n" + bytes(18))


class RuleTests(unittest.TestCase):
    def keywords(self, piece=False, skirt=None, **covered):
        shares = dict.fromkeys(coverage.REGIONS, 1.0) | covered
        slots = frozenset({49 if piece else armor.BODY_SLOT})
        item = armor.Outfit(plugins.Armor((0x800, "a.esp"), "A.esp", "A.esp", slots=slots), "", [], piece=piece,
                            measured=coverage.Measured(shares, shares, True), skirt=skirt)
        return armor.and_keywords(item, bool(skirt)), armor.sla_keywords(item)

    def test_outfits(self):
        self.assertEqual(self.keywords(), ([], []))
        self.assertEqual(self.keywords(thighs=0, belly=0, back=0), ([], []))
        self.assertEqual(self.keywords(chest=0, groin=0, butt=0), (["AND_EffectivelyNaked"], ["EroticArmor"]))
        # The top of a bikini that is open where it should cover: not naked, but a bra that does not cover.
        top = dict.fromkeys(coverage.REGIONS, 0)
        self.assertEqual(self.keywords(**top | {"breasts": 0.8}), (["AND_Bra_NoCover", "AND_ArmorBottom_NoCover"], ["EroticArmor"]))
        self.assertEqual(self.keywords(**top | {"breasts": 0.4}), (["AND_EffectivelyNaked"], ["EroticArmor"]))
        self.assertEqual(self.keywords(**top | {"breasts": 0.8, "belly": 1}), (["AND_EffectivelyNaked"], ["EroticArmor"]))
        self.assertEqual(self.keywords(butt=0), (["AND_ArmorTop", "AND_Thong"], ["SLA_ArmorHalfNaked"]))
        self.assertEqual(self.keywords(butt=0, belly=0, back=0, thighs=0),
                         (["AND_Bra", "AND_Thong"], ["SLA_ArmorHalfNakedBikini"]))
        self.assertEqual(self.keywords(chest=0), (["AND_ArmorTop_NoCover", "AND_ArmorBottom"], ["SLA_ArmorHalfNaked"]))
        self.assertEqual(self.keywords(chest=0, belly=0, back=0, thighs=0),
                         (["AND_Bra_NoCover", "AND_Underwear"], ["SLA_ArmorHalfNaked"]))
        self.assertEqual(self.keywords(groin=0),
                         (["AND_ArmorTop", "AND_ArmorBottom_NoCover", "AND_AssCurtain"], ["SLA_ArmorHalfNaked"]))
        self.assertEqual(self.keywords(groin=0, butt=0), (["AND_ArmorTop", "AND_ArmorBottom_NoCover"], ["SLA_ArmorHalfNaked"]))
        self.assertEqual(self.keywords(chest=0, groin=0),
                         (["AND_ArmorTop_NoCover", "AND_ArmorBottom_NoCover", "AND_AssCurtain"], ["EroticArmor"]))

    def test_short_skirts(self):
        def skirt(length=5, legs=5, lined=False, skirts=True, tags=(), **more):
            shares = dict.fromkeys(coverage.REGIONS, 1.0) | {name: v for name, v in more.items() if name in coverage.REGIONS}
            item = armor.Outfit(plugins.Armor((0x800, "a.esp"), "A.esp", "A.esp", slots=frozenset({more.get("slot", armor.BODY_SLOT)})),
                                "", [], measured=coverage.Measured(shares, shares, True), device=more.get("device", False),
                                skirt=coverage.Skirt(length, legs, lined), tags=dict.fromkeys(tags, "x"))
            return armor.and_keywords(item, skirts), armor.baka_keywords(item), item
        curtains, risky = ["AND_PelvicFlashRisk", "AND_AssFlashRisk"], ["AND_PelvicFlashRiskHigh", "AND_AssFlashRiskHigh"]
        sla = ["SLA_MiniSkirt"]
        self.assertEqual(skirt()[:2], (["AND_ArmorTop", "AND_Miniskirt", *curtains], sla))
        self.assertEqual(skirt(lined=True)[0], ["AND_ArmorTop", "AND_Miniskirt", *curtains, "AND_Underwear"])
        self.assertEqual(skirt(3)[0], ["AND_ArmorTop", "AND_Miniskirt", *risky])  # the shorter, the sooner it shows what is under it
        self.assertEqual(skirt(belly=0, back=0)[0], ["AND_Bra", "AND_Miniskirt", *curtains])
        self.assertEqual(skirt(chest=0)[0], ["AND_ArmorTop_NoCover", "AND_Miniskirt", *curtains])
        self.assertTrue(skirt(1)[2].mini and skirt(armor.SHORT)[2].mini)
        # Not short, a tunic over trousers, nothing behind, nothing in front: no skirt to either mod.
        for other in (skirt(0), skirt(armor.SHORT + 1), skirt(legs=1), skirt(butt=0), skirt(groin=0), skirt(slot=49)):
            self.assertFalse(other[2].mini)
            self.assertNotIn("AND_Miniskirt", other[0])
            self.assertEqual(other[1], [])
        self.assertEqual(skirt(armor.SHORT + 1)[0], [])
        self.assertEqual(skirt(butt=0)[0], ["AND_ArmorTop", "AND_Thong"])
        # Without AND's keyword for it the outfit is what it was before: one that covers.
        self.assertEqual((skirt(skirts=False)[0], skirt(chest=0, skirts=False)[0]), ([], ["AND_ArmorTop_NoCover", "AND_ArmorBottom"]))
        self.assertEqual((skirt(device=True)[1], skirt(tags=["SLA_ArmorPretty"])[1]), ([], []))
        self.assertEqual(armor.shows(skirt()[2]), "covers chest, groin and butt; a short skirt")
        self.assertEqual(armor.shows(skirt(chest=0)[2]), "chest bare; a short skirt")
        self.assertEqual(armor.skirt_words(skirt()[2]), "The skirt ends 5 units below the crotch, with nothing under it.")
        self.assertEqual(armor.skirt_words(skirt(lined=True)[2]), "The skirt ends 5 units below the crotch, with something worn under it.")
        self.assertEqual(armor.skirt_words(skirt(20)[2]), "")

    def test_leotards(self):
        def word(leotards=True, slot=armor.BODY_SLOT, women="covered", device=False, **covered):
            shares = dict.fromkeys(coverage.REGIONS, 1.0) | {"butt": 0.45, "thighs": 0, "back": 0.3} | covered
            return armor.sla_keywords(armor.Outfit(
                plugins.Armor((0x800, "a.esp"), "A.esp", "A.esp", slots=frozenset({slot})), "", [], women=women, device=device,
                measured=coverage.Measured(shares, shares, True)), leotards)
        leotard, half = ["SLA_ArmorLewdLeotard"], ["SLA_ArmorHalfNaked"]
        self.assertEqual((word(), word(butt=0, back=0, waist=0.5), word(cleavage=0)), (leotard,) * 3)
        self.assertEqual(word(leotards=False), half)  # an SLA without that keyword
        self.assertEqual((word(thighs=1), word(waist=0), word(groin=0), word(chest=0)), (half,) * 4)
        self.assertEqual(word(belly=0), ["SLA_ArmorHalfNakedBikini"])
        self.assertEqual((word(women="skirt"), word(women="tight"), word(women="lined"), word(device=True)), (half,) * 4)
        self.assertEqual((word(butt=1), word(slot=49)), ([], []))

    def test_outfit_words(self):
        def words(women="covered", **covered):
            shares = dict.fromkeys(coverage.REGIONS, 1.0) | covered
            return [name.removeprefix("ORF_") for name in armor.orf_keywords(armor.Outfit(
                plugins.Armor((0x800, "a.esp"), "A.esp", "A.esp", slots=frozenset({armor.BODY_SLOT})), "", [], women=women,
                measured=coverage.Measured(shares, shares, True)))]
        self.assertEqual((words(), words(belly=0, waist=0, back=0)), ([], []))
        self.assertEqual((words(chest=0), words(groin=0), words(butt=0)), (["Revealing"],) * 3)
        self.assertEqual(words(chest=0, groin=0), ["Revealing", "NearlyNaked"])
        self.assertEqual(words(butt=0, belly=0, thighs=0), ["Revealing", "NearlyNaked"])
        self.assertEqual((words(cleavage=0), words(cleavage=0, chest=0)), (["Cleavage"], ["Revealing"]))
        self.assertEqual((words(thighs=0), words("skirt", thighs=0), words("tight", thighs=0), words("lined", thighs=0)),
                         ([], ["ShortSkirt"], ["ShortSkirt"], ["ShortSkirt"]))
        self.assertEqual((words("skirt"), words("skirt", thighs=0, butt=0)), ([], ["Revealing"]))

    def test_every_partly_bare_outfit_names_both_halves(self):
        """An AND keyword takes the item off "covers everything", so one half alone would bare the other."""
        bottoms = {"AND_ArmorBottom", "AND_ArmorBottom_NoCover", "AND_Thong", "AND_Underwear", "AND_Miniskirt"}
        for bits in range(2 ** len(coverage.REGIONS)):
            shares = {name: float(not bits >> i & 1) for i, name in enumerate(coverage.REGIONS)}
            for skirt in (None, coverage.Skirt(5, 5, False)):
                found, _ = self.keywords(skirt=skirt, **shares)
                if found and found != ["AND_EffectivelyNaked"]:
                    self.assertTrue({"AND_ArmorTop", "AND_ArmorTop_NoCover", "AND_Bra", "AND_Bra_NoCover"} & set(found), shares)
                    self.assertTrue(bottoms & set(found), shares)

    def test_hair(self):
        """SPH: each keyword by itself, for a body outfit by what shows, for a piece by its slot and its cloth."""
        def hair(slots=(armor.BODY_SLOT,), whole="", tags=(), lies=(), **covered):
            shares = dict.fromkeys(coverage.REGIONS, 1.0) | covered
            item = armor.Outfit(plugins.Armor((0x800, "a.esp"), "A.esp", "A.esp", slots=frozenset(slots)), "", [], whole=whole,
                                measured=coverage.Measured(shares, shares, True, dict(lies)), tags=dict.fromkeys(tags, "x"))
            return [name.removeprefix("SPH_Revealing_") for name in armor.sph_keywords(item)], item
        self.assertEqual((hair()[0], hair(chest=0, butt=0, belly=0, thighs=0)[0]), ([], []))
        self.assertEqual((hair(groin=0)[0], hair(armpits=0)[0], hair(groin=0, armpits=0.4)[0]), (["Pubis"], ["Armpits"], ["Pubis", "Armpits"]))
        # Under a skirt with nothing worn there; not where male genitals would stick out, as hair lies under that cloth.
        self.assertEqual([hair(whole=state)[0] for state in ("skirt", "tight", "lined", "covered")], [["Pubis"], [], [], []])
        # It has no word for an item that covers, so a keyword says nothing about the other place.
        told = hair(groin=0, armpits=0, tags=["SPH_Revealing_Pubis"])
        self.assertEqual((told[0], told[1].tagged(armor.SPH)), (["Armpits"], False))
        told = hair(groin=0, armpits=0, tags=["SPH_Revealing_Pubis", "sph_revealing_armpits"])
        self.assertEqual((told[0], told[1].tagged(armor.SPH)), ([], True))
        self.assertEqual(hair(groin=0, armpits=0, tags=["SOS_Revealing"])[0], ["Pubis", "Armpits"])
        # A separate piece: only in the slots SPH looks at for that place.
        bare = dict.fromkeys(coverage.REGIONS, 0.0)
        self.assertEqual([hair((slot,), **bare)[0] for slot in (49, 52, 56, 61)], [["Pubis"]] * 4)
        self.assertEqual((hair((59,), **bare)[0], hair((49, 59), **bare)[0]), (["Armpits"], ["Pubis", "Armpits"]))
        self.assertEqual([hair((slot,), **bare)[0] for slot in (31, 37, 45, 48, 55, 60)], [[]] * 6)
        self.assertEqual((hair((52,), **bare | {"groin": 1.0})[0], hair((59,), **bare | {"armpits": 0.6})[0]), ([], []))
        self.assertEqual(hair((49, 59), **bare | {"groin": 1.0})[0], ["Armpits"])
        self.assertEqual(armor.shows(hair(armpits=0)[1]), "covers chest, groin and butt, not armpits")
        self.assertEqual(armor.shows(hair(whole="skirt")[1]), "covers chest, groin and butt; open from below on women")
        self.assertEqual(armor.groin_words(hair(whole="skirt")[1]), "On a woman the groin is covered, but open from below.")
        # Never where cloth lies in the hair, on a quarter of that skin or more: each place by itself.
        both = {"groin": 0, "armpits": 0}
        self.assertEqual([hair(lies={"pubis": share}, **both)[0] for share in (0.24, 0.25)], [["Pubis", "Armpits"], ["Armpits"]])
        self.assertEqual((hair(lies={"armpits": 0.3}, **both)[0], hair(lies={"pubis": 1.0, "armpits": 1.0}, **both)[0]), (["Pubis"], []))
        self.assertEqual((hair(whole="skirt", lies={"pubis": 0.5})[0], hair((49, 59), lies={"pubis": 0.5}, **bare)[0]), ([], ["Armpits"]))
        self.assertEqual([armor.hair_words(hair(lies=lies, **both)[1]) for lies in ({}, {"pubis": 0.5}, {"pubis": 0.5, "armpits": 0.5})],
                         ["", "Cloth lies where pubic hair grows.", "Cloth lies where pubic hair grows. Cloth lies where armpit hair grows."])
        # Not said of an item that covers the place anyway, of one in another slot, or of one somebody tagged.
        self.assertEqual([armor.hair_words(item) for _, item in (
            hair(lies={"pubis": 1.0, "armpits": 1.0}), hair((45,), lies={"pubis": 1.0}, **bare),
            hair(lies={"pubis": 1.0}, tags=["SPH_Revealing_Pubis"], **both))], ["", "", ""])

    def test_separate_pieces_only_say_what_they_cover(self):
        bare = dict.fromkeys(coverage.REGIONS, 0.0)
        self.assertEqual(self.keywords(True, **bare | {"chest": 1.0}), (["AND_Bra"], []))
        self.assertEqual(self.keywords(True, **bare | {"groin": 1.0}), (["AND_Thong"], []))
        self.assertEqual(self.keywords(True, **bare | {"groin": 1.0, "butt": 1.0}), (["AND_Underwear"], []))

    def test_names_of_children_and_teenagers(self):
        for name in ("Teenager Slim Naked", "BodyRegularTeenager", "Children's Clothes", "ClothesChild01", "Kids Tunic", "Teen"):
            self.assertTrue(armor.MINOR.search(name), name)
        for name in ("Fourteenth Legion", "Canteen", "Kidnapper's Garb", "Thirteen", "Skid Plate"):
            self.assertFalse(armor.MINOR.search(name), name)


class WordsTests(unittest.TestCase):
    """One text for both readers: English in the report, translated where the window shows it."""

    def setUp(self):
        saved = (dict(i18n._catalog), i18n._plural, i18n._lang)

        def restore():
            i18n._catalog.clear()
            i18n._catalog.update(saved[0])
            i18n._plural, i18n._lang = saved[1], saved[2]

        self.addCleanup(restore)
        i18n._catalog.clear()
        i18n._plural = None

    def test_what_the_window_translates_is_in_the_template(self):
        """A keyword, a groin state or a region added without its mark would stay English for good."""
        template = Path(__file__).resolve().parent.parent / "slsbpatcher" / "language" / "slsbpatcher.pot"
        text = template.read_text(encoding="utf-8")
        words = [when for family in armor.MEASURED.values() for _name, when in family]
        words += [*armor.GROIN.values(), *coverage.REGIONS]
        self.assertEqual([word for word in words if f'msgid "{word}"\n' not in text], [])

    def test_the_kid_folder_problem(self):
        files = SimpleNamespace(kid_unread=[f"{letter}_KID.ini" for letter in "abcdefg"], kid_version=(5, 0, 1),
                                kid_folder=armor.KID_FOLDER)
        problem = armor._unread(files)
        self.assertEqual(problem, (
            "KID 5.0.1 only reads files in Data/KeywordItemDistributor, and 7 KID files of other mods are in the Data "
            "folder itself, so their keywords are missing: a_KID.ini, b_KID.ini, c_KID.ini, d_KID.ini, e_KID.ini and "
            "2 more. Update those mods, or let powerofthree's Config Updater move the files, then run slsbPatcher again"))
        older = armor._unread(SimpleNamespace(kid_unread=["a_KID.ini"], kid_version=(4, 1, 0), kid_folder=""))
        self.assertEqual(older, (
            "KID 4.1.0 only reads files in the Data folder itself, and 1 KID file of other mods is in "
            "Data/KeywordItemDistributor, so their keywords are missing: a_KID.ini. Update KID to version 5 or later, "
            "then run slsbPatcher again"))
        i18n._catalog.update({"the Data folder itself": "DATA", "%(names)s and %(count)d more": "%(names)s +%(count)d",
                              "Update KID to version 5 or later": "UPDATE"})
        self.assertIn("are in DATA, so their keywords are missing: a_KID.ini, b_KID.ini, c_KID.ini, d_KID.ini, e_KID.ini +2.",
                      i18n.shown(problem))
        self.assertIn("a_KID.ini. UPDATE, then run", i18n.shown(older))
        self.assertIn("the Data folder itself", problem)  # the report's line did not change with the language

    def test_a_reason_out_of_the_cache_is_the_same_text(self):
        def odd(_body, _meshes):
            raise ValueError("bad mesh")

        reason = armor._try(odd, None, [])
        self.assertEqual(reason, "cannot be measured, ValueError: bad mesh")
        note = armor._note(json.loads(json.dumps(reason)))  # as the cache hands it back
        self.assertEqual(note, reason)
        i18n._catalog["cannot be measured, %(error)s"] = "nicht messbar, %(error)s"
        self.assertEqual(i18n.shown(note), "nicht messbar, ValueError: bad mesh")
        self.assertEqual(i18n.shown(armor._note("x.nif is not a mesh")), "x.nif is not a mesh")

    def test_every_groin_state_has_its_words(self):
        for state, words in armor.GROIN.items():
            self.assertEqual(armor.groin_words(SimpleNamespace(women="", whole="", men=state)), f"On a man the groin is {words}.")
        i18n._catalog.update({"covered, also under the skirt": "LINED", "man": "MAN"})
        self.assertEqual(armor.groin_words(SimpleNamespace(women="", whole="", men="lined"), i18n._fmt),
                         "On a MAN the groin is LINED.")
        self.assertEqual(armor._and(["chest", "belly", "groin"]), "chest, belly and groin")
        i18n._catalog.update({"belly": "BELLY", " and ": " + "})
        self.assertEqual(armor._and(["chest", "belly", "groin"], i18n._fmt), "chest, BELLY + groin")


class LoadOrderTests(unittest.TestCase):
    """Tests on a made-up load order, scanned once."""
    PLUGINS = MAKE = None

    @classmethod
    def setUpClass(cls):
        if not cls.PLUGINS:
            raise unittest.SkipTest("the base of the classes below")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name).resolve()
        cls.data = root / "Data"
        # The game's own Data folder goes by the plugins.txt in the user's profile: here, one of the test's.
        lists = root / "local" / "Skyrim Special Edition"
        lists.mkdir(parents=True)
        (lists / "plugins.txt").write_text("# made up\n" + cls.PLUGINS, encoding="utf-8")
        home = mock.patch.dict(os.environ, {"SLSBPATCHER_HOME": str(root / "home"), "LOCALAPPDATA": str(root / "local")})
        home.start()
        cls.addClassCleanup(home.stop)
        (root / "home").mkdir()
        # The tool asks for its home once and remembers the answer, and other tests asked before:
        # without this, the window test would write into the settings of whoever runs the tests.
        for remembered in (install.tool_folder, install.mo2):
            remembered.cache_clear()
            cls.addClassCleanup(remembered.cache_clear)
        assert install.settings_path().is_relative_to(root), install.settings_path()
        cls.MAKE(cls.data)
        cls.found = armor.scan([cls.data])

    def options(self, out="out", **more):
        return armor.Options([self.data], Path(self.tmp.name, out), **more)

    def setUp(self):
        # The tests assert English text, while the machine they run on may be Chinese.
        i18n.install_locale("en")

    def decided(self, **more):
        outcome = armor.execute(self.options(dry_run=True, **more), self.found)
        self.assertEqual(outcome.problems, [])
        return {d.outfit.name: d.keywords for d in outcome.decisions}


class ArmorRunTests(LoadOrderTests):
    """The whole page: scan a load order, decide, write."""
    PLUGINS, MAKE = "*AND.esp\n*SLA.esp\n*Outfits.esp\nUnticked.esp\n", staticmethod(make_load_order)

    def test_what_gets_which_keywords(self):
        naked = ["AND_EffectivelyNaked", "EroticArmor"]
        self.assertEqual(self.decided(), {
            "Bikini": ["AND_Bra", "AND_Thong", "SLA_ArmorHalfNakedBikini"],
            "Glass Dress": naked,
            "Kidnapper Strap": naked,
            "Loincloth": ["AND_ArmorTop_NoCover", "AND_Thong", "SLA_ArmorHalfNaked"],
            "Loincloth Bra": ["AND_Bra"],
            "Strap": naked,
            "Tagged Bikini": ["SLA_ArmorHalfNakedBikini"],  # had an AND keyword of its own
            "Tagged Strap": ["AND_EffectivelyNaked"],       # had an SLA keyword from the KID file
        })
        self.assertEqual({note: [o.name for o in items] for note, items in armor.not_measured(self.found).items()},
                         {"its mesh is not in the load order": ["Lost Dress"],
                          "named for a child or teenager, never tagged": ["Teenager Strap"]})

    def test_one_family_only(self):
        no_and, no_sla = ([name for name, _ in armor.MEASURED[family]] for family in (armor.AND, armor.SLA))
        self.assertEqual(self.decided(withheld=no_and)["Strap"], ["EroticArmor"])
        self.assertEqual(self.decided(withheld=no_sla)["Strap"], ["AND_EffectivelyNaked"])
        self.assertNotIn("Tagged Bikini", self.decided(withheld=no_sla))
        report = armor.execute(self.options(dry_run=True, withheld=no_and + ["EroticArmor"]), self.found).summary
        self.assertIn(f"  {armor.AND}: turned off in the options.", report)
        self.assertIn("Not given out: EroticArmor.", "\n".join(report))

    def test_single_keywords_turned_off(self):
        got = self.decided(withheld=["and_thong", "EroticArmor"])
        self.assertEqual((got["Bikini"], got["Strap"]), (["AND_Bra", "SLA_ArmorHalfNakedBikini"], ["AND_EffectivelyNaked"]))
        # Picked for one item it is written all the same.
        got = self.decided(withheld=["EroticArmor"], by_hand={"0x902~outfits.esp": {"EroticArmor": True}})
        self.assertEqual((got["Strap"], got["Glass Dress"]), (["AND_EffectivelyNaked", "EroticArmor"], ["AND_EffectivelyNaked"]))

    def test_left_alone(self):
        options = self.options(dry_run=True, skip_outfits=["0x902~outfits.esp"])
        outcome = armor.execute(options, self.found)
        self.assertEqual([o.name for o in outcome.left_alone], ["Strap"])
        self.assertNotIn("Strap", [d.outfit.name for d in outcome.decisions])
        self.assertEqual(self.decided(skip_plugins=["outfits.esp"]), {})

    def test_the_written_file_does_what_was_decided(self):
        outcome = armor.execute(self.options("written", zip=True), self.found)
        self.assertEqual((outcome.code, outcome.written), (0, 1))
        path = outcome.out / armor.KID_FILE
        records = plugins.load([self.data / name for name in ("Skyrim.esm", "AND.esp", "SLA.esp", "Outfits.esp")])
        lines = kid.read_lines(path, records)
        given = kid.Distribution(records, lines, lambda keyword: True)
        got = {given.armors[i].name: {k for k in keywords} for i, keywords in given.added.items()}
        self.assertEqual(got, {d.outfit.name: {k.lower() for k in d.keywords} for d in outcome.decisions})
        self.assertTrue(engine.zip_path(outcome.out).is_file())

        # The output, installed over the load order, must not count as tags the outfits had already.
        again = armor.execute(armor.Options([self.data, outcome.out], self.options().out, dry_run=True))
        self.assertEqual(again.problems, [])
        self.assertEqual(len(again.decisions), len(outcome.decisions))

    def test_the_pages_keep_their_hands_off_each_others_files(self):
        options = self.options("shared")
        scenes = {"SKSE/SexLab/Registry/A.slr": b"a"}
        out = engine.write_files(options.out, options.inputs, scenes)
        armor.execute(options, self.found)
        self.assertTrue((out / "SKSE/SexLab/Registry/A.slr").is_file())
        engine.write_files(options.out, options.inputs, {"SKSE/SexLab/Registry/B.slr": b"b"})
        self.assertFalse((out / "SKSE/SexLab/Registry/A.slr").exists())
        self.assertTrue((out / armor.KID_FILE).is_file())
        manifest = json.loads((out / "slsbPatcher/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["files"], manifest["armor_files"]), (["SKSE/SexLab/Registry/B.slr"], [armor.KID_FILE]))
        # Nothing left to tag: this page's file goes, the other page's stays.
        outcome = armor.execute(self.options("shared", skip_plugins=["outfits.esp"]), self.found)
        self.assertEqual((outcome.written, outcome.out), (0, out))
        self.assertFalse((out / armor.KID_FILE).exists())
        self.assertTrue((out / "SKSE/SexLab/Registry/B.slr").is_file())

    def test_pictures(self):
        by_name = {o.name: o for o in self.found.outfits + self.found.pieces}
        for name in ("Bikini", "Robe", "Loincloth Bra", "Kidnapper Strap", "Tagged Bikini"):
            picture = armor.picture(by_name[name], self.found)
            self.assertIsInstance(picture, preview.Picture, name)
            self.assertIn(by_name[name].measured, (None, picture.look.measured), name)
        self.assertIn("never tagged", armor.picture(by_name["Teenager Strap"], self.found))
        self.assertIn("not in the load order", armor.picture(by_name["Lost Dress"], self.found))

    def test_a_problem_is_english_in_the_report_and_translated_in_the_window(self):
        minor = next(o.key for o in self.found.all() if o.minor)
        options = self.options(dry_run=True, by_hand={minor: {"EroticArmor": True}})
        outcome = armor.execute(options, self.found)
        [problem] = outcome.problems
        self.assertRegex(problem,
                         r"^Teenager Strap \(0x[0-9A-Fa-f]+~Outfits\.esp\): named for a child or teenager, never tagged$")
        words = {"named for a child or teenager, never tagged": "KIND", "%(item)s: %(note)s": "%(item)s = %(note)s",
                 "its mesh is not in the load order": "FEHLT", "No preview: %(note)s.": "Nichts: %(note)s."}
        with mock.patch.dict(i18n._catalog, words):
            self.assertRegex(i18n.shown(problem), r"^Teenager Strap \(.+\) = KIND$")
            self.assertEqual(sorted(i18n.shown(note) for note in armor.not_measured(self.found)), ["FEHLT", "KIND"])
            lost = next(o for o in self.found.outfits if o.name == "Lost Dress")
            self.assertEqual(armor.picture(lost, self.found), "Nichts: FEHLT.")
            self.assertEqual((armor.shows(lost), armor.shows(lost, i18n._fmt)), ("its mesh is not in the load order", "FEHLT"))
            report = "\n".join(armor.execute(options, self.found).report)
        self.assertIn("named for a child or teenager, never tagged", report)
        self.assertNotIn("KIND", report)

    def test_nothing_to_write_makes_no_folder(self):
        outcome = armor.execute(self.options("none", skip_plugins=["outfits.esp"]), self.found)
        self.assertIsNone(outcome.out)
        self.assertFalse(Path(self.tmp.name, "none").exists())

    def test_measurements_are_kept(self):
        with mock.patch.object(coverage, "measure", side_effect=AssertionError("measured again")):
            again = armor.scan([self.data])
        self.assertEqual([(o.name, o.measured, o.note) for o in again.outfits],
                         [(o.name, o.measured, o.note) for o in self.found.outfits])

    def test_a_load_order_without_either_mod(self):
        data = Path(self.tmp.name, "bare")
        for rel in ("Skyrim.esm", armor.BODY):
            (data / rel).parent.mkdir(parents=True, exist_ok=True)
            (data / rel).write_bytes((self.data / rel).read_bytes())
        (data / "Outfits.esp").write_bytes(make_plugin(["Skyrim.esm"], [arma(0x01000801, r"x\y.nif"),
                                                                        armo(0x01000800, "Dress", 0x01000801)]))
        outcome = armor.execute(armor.Options([data], Path(self.tmp.name, "never")))
        self.assertIn("Skyrim Pubic Hair, Clothing and Armor Exposure and Outfit Recognition Framework is in the load order: "
                      "there are no", " ".join(outcome.problems))
        self.assertIsNone(outcome.out)

    def test_command_line(self):
        from slsbpatcher import cli
        out = Path(self.tmp.name, "cli")
        with mock.patch("builtins.print"), mock.patch("sys.stderr"), mock.patch.object(cli, "runlog"):
            self.assertEqual(cli.main(["--armor", str(self.data), "-o", str(out), "--skip-armor", "0x902~Outfits.esp"]), 0)
            written = (out / armor.KID_FILE).read_text(encoding="utf-8")
            self.assertIn("0x901~Outfits.esp", written)
            self.assertNotIn("0x902~Outfits.esp", written)
            self.assertEqual(cli.main(["--armor", str(self.data), "-o", str(out), "--without", "and", "--without", "eroticarmor",
                                       "--give", "0x00902~Outfits.esp=EroticArmor,AND_Bra",
                                       "--withhold", "0x901~outfits.esp=SLA_ArmorHalfNakedBikini"]), 0)
            written = [line for line in (out / armor.KID_FILE).read_text(encoding="utf-8").splitlines() if "Keyword =" in line]
            self.assertEqual(sorted(written), [
                "Keyword = AND_Bra|Armor|0x902~Outfits.esp", "Keyword = EroticArmor|Armor|0x902~Outfits.esp",
                "Keyword = SLA_ArmorHalfNakedBikini|Armor|0x905~Outfits.esp", "Keyword = SLA_ArmorHalfNaked|Armor|0x909~Outfits.esp"])
            for wrong in (["--armor", "--no-convert"], ["--without", "SLA"], ["--armor", "--without", "SLA_Nothing"],
                          ["--armor", "--give", "EroticArmor"], ["--armor", "--give", "0x902~Outfits.esp="]):
                with self.assertRaises(SystemExit):
                    cli.main([str(self.data), *wrong])

    def test_window(self):
        try:
            import tkinter
            root = tkinter.Tk()
        except (ImportError, RuntimeError) as error:
            self.skipTest(f"no window here: {error}")
        except Exception as error:  # TclError: no display
            self.skipTest(f"no window here: {error}")
        from slsbpatcher import gui
        root.withdraw()
        failed, saved = [], []
        out = Path(self.tmp.name, "window")
        with mock.patch.object(gui.messagebox, "showerror", lambda *a: failed.append(a)), \
                mock.patch.object(gui, "_load_settings", lambda: {"out": str(out)}), \
                mock.patch.object(gui, "_save_settings", saved.append):
            app = gui.App(root, [self.data])
            self.addCleanup(gc.collect)  # here, not in a later test's worker thread: Tk's variables die where they were made
            root.report_callback_exception = lambda *a: failed.append(a)

            def wait(until):
                end = time.time() + 30
                while time.time() < end and not (until() and not app.busy and not app.pending and not app._preview_job):
                    root.update()
                    time.sleep(0.01)
                self.assertTrue(until(), app.status_var.get())

            try:
                wait(lambda: app.scanned)
                app.pages.select(1)
                page = app.armor
                wait(lambda: page.outcome)
                self.assertEqual((app.page, len(page.rows), list(page.plugins)), ("armor", 8, ["outfits.esp"]))
                self.assertEqual(len(page.outfits_tree.get_children()), 8)
                self.assertIn("8 items to tag", app.status_var.get())

                page.set_outfit("0x902~outfits.esp", False)
                app._changed()
                wait(lambda: len(page.outcome.left_alone) == 1)
                page.set_plugin("outfits.esp", False)
                self.assertFalse(any(map(page.outfit_on, page.rows)))
                page.set_outfit("0x901~outfits.esp", True)  # one of an unticked plugin: only that one
                self.assertEqual([key for key in page.rows if page.outfit_on(key)], ["0x901~outfits.esp"])
                page.set_plugin("outfits.esp", True)
                self.assertTrue(all(map(page.outfit_on, page.rows)))

                tab, tree = page.preview, page.outfits_tree
                self.assertEqual(tab.picture, tab.EMPTY)
                tree.selection_set("0x901~outfits.esp")
                wait(lambda: isinstance(tab.picture, preview.Picture) and not tab._load_job)
                self.assertIn("AND_Bra", tab.detail.cget("text"))
                self.assertEqual(tab.shares["groin"].cget("text"), "100%")
                self.assertTrue(tab.ticked.get())
                tab.ticked.set(False)
                tab._tick()
                self.assertFalse(page.outfit_on("0x901~outfits.esp"))
                wait(lambda: len(page.outcome.left_alone) == 1)
                self.assertEqual((tab.key, tab.ticked.get()), ("0x901~outfits.esp", False))
                page.set_outfit("0x901~outfits.esp", True)
                app._changed()
                with mock.patch("os.startfile", side_effect=OSError, create=True), \
                        mock.patch("slsbpatcher.armorgui.open_folder") as opened:
                    page._open_mesh(self.data / "meshes/x/bikini_1.nif")
                opened.assert_called_once()

                app.search_var.set("teenager")
                tree.selection_set("0x907~outfits.esp")
                wait(lambda: tab.key == "0x907~outfits.esp" and not tab._load_job)
                self.assertIn("never tagged", tab.picture)

                app.search_var.set("robe")  # finds an outfit that gets nothing, and says why
                [row] = page.outfits_tree.get_children()
                self.assertIn("covering outfit needs none", page.outfits_tree.set(row, "status"))
                app.search_var.set("")

                app._start("run")
                wait(lambda: page.outcome.written)
                self.assertTrue((out / armor.KID_FILE).is_file())
                self.assertIn("SUMMARY", page.report_text.get("1.0", "end"))
                app.pages.select(0)
                wait(lambda: app.page == "scenes")
                self.assertNotEqual(app.run_button.cget("text"), "Done. Run again")
            finally:
                app._close()
        self.assertEqual(failed, [])
        self.assertEqual((saved[-1]["armor_keywords_off"], saved[-1]["armor_skip_outfits"], saved[-1]["page"]), ([], [], "scenes"))


def make_ube_order(data: Path) -> None:
    """Outfits for UBE's races: one with no other look, one with both. The other body is bigger, so
    what fits UBE's lies under its skin."""
    name, positions, *rest = SKIN
    put(data, armor.KID_DLL, b"")
    put(data, armor.BODY, make_nif([(name, positions * np.array((1, 1.3, 1), np.float32), *rest)]))
    put(data, armor.UBE_BODY, make_nif([SKIN]))
    put(data, "Skyrim.esm", make_plugin([], []))
    put(data, "AND.esp", make_plugin(["Skyrim.esm"], kywd(0x01000800, AND_KEYWORDS)))
    put(data, "SLA.esp", make_plugin(["Skyrim.esm"], kywd(0x01000800, SLA_KEYWORDS + CLOTHING)))
    put(data, "meshes/!ube/z/bikini_1.nif", outfit(CHEST, FRONT))
    put(data, "meshes/!ube/z/thong_1.nif", outfit(FRONT))
    put(data, "meshes/z/robe_1.nif", outfit(SKIRT))
    for place in ("actors/hair", "body/femalebody"):
        put(data, f"meshes/!ube/{place}_1.nif", outfit(FRONT))
    # Masters: Skyrim.esm 00, UBE_AllRace.esp 01, its own records 02.
    nord, breton = 0x0105A184, 0x01005734
    skin = [arma(0x01000800, r"!UBE\Body\femalebody_1.nif", breton), armo(0x01000900, "UBE Skin", 0x01000800)]
    put(data, "UBE_AllRace.esp", make_plugin(["Skyrim.esm"], skin))
    kind, form_id, both = armo(0x02000901, "Both", 0x02000801)[:3]
    put(data, "Shop.esp", make_plugin(["Skyrim.esm", "UBE_AllRace.esp"], [
        arma(0x02000800, r"!UBE\z\bikini_1.nif", nord), arma(0x02000801, r"z\robe_1.nif"),
        arma(0x02000802, r"!UBE\z\thong_1.nif", breton), arma(0x02000803, r"!UBE\Actors\hair_1.nif", breton),
        arma(0x02000804, r"!UBE\z\bikini_1.nif", 0x13740),
        armo(0x02000900, "UBE Bikini", 0x02000800),
        (kind, form_id, both + sub("MODL", struct.pack("<I", 0x02000800))),
        armo(0x02000902, "UBE Thong", 0x02000802, slots=(49,)),
        armo(0x02000903, "UBE Hair", 0x02000803, slots=(52,)),
        armo(0x02000904, "Lizard Bikini", 0x02000804)]))


class UbeOrderTests(LoadOrderTests):
    """Outfits that only UBE's races can wear."""
    PLUGINS, MAKE = "*AND.esp\n*SLA.esp\n*UBE_AllRace.esp\n*Shop.esp\n", staticmethod(make_ube_order)
    GOT = {"UBE Bikini": ["AND_Bra", "AND_Thong", "SLA_ArmorHalfNakedBikini"], "UBE Thong": ["SLA_ThongT"]}

    def without(self, name: str, *gone: str) -> Path:
        """The load order in another folder, some files short."""
        data = Path(self.tmp.name, name)
        shutil.copytree(self.data, data)
        for rel in gone:
            (data / rel).unlink()
        return data

    def test_what_gets_which_keywords(self):
        self.assertEqual(self.decided(), self.GOT)
        self.assertEqual({o.name: o.ube for o in self.found.all()}, {"UBE Bikini": True, "Both": False, "UBE Thong": True})

    def test_each_on_its_own_body(self):
        by_name = {o.name: o for o in self.found.all()}
        self.assertEqual(by_name["UBE Bikini"].bare(), ["butt"])
        mesh = (self.data / "meshes/!ube/z/bikini_1.nif").read_bytes()
        self.assertLess(coverage.measure(self.found.figures[False], [mesh]).covered["groin"], coverage.BARE_BELOW)
        report = "\n".join(armor.execute(self.options(dry_run=True), self.found).summary)
        self.assertRegex(report, r"Measured on the body of .+, and outfits only for UBE on that of .+\.")
        self.assertIsInstance(armor.picture(by_name["UBE Bikini"], self.found), preview.Picture)

    def test_measurements_are_kept(self):
        with mock.patch.object(coverage, "measure", side_effect=AssertionError("measured again")):
            again = armor.scan([self.data])
        self.assertEqual([(o.name, o.measured) for o in again.all()], [(o.name, o.measured) for o in self.found.all()])

    def test_one_body_stands_in_for_the_other(self):
        alone = armor.scan([self.without("alone", armor.BODY)])
        self.assertEqual((alone.problems, alone.body, bool(alone.ube_body)), ([], "", True))
        self.assertEqual({o.name: bool(o.measured) for o in alone.outfits}, {"UBE Bikini": True, "Both": True})
        other = armor.scan([self.without("other", armor.UBE_BODY)])
        self.assertEqual((other.problems, bool(other.body), other.ube_body), ([], True, ""))
        self.assertEqual({o.name: bool(o.measured) for o in other.outfits}, {"UBE Bikini": True, "Both": True})
        none = armor.scan([self.without("none", armor.BODY, armor.UBE_BODY)])
        self.assertEqual((len(none.problems), none.figures), (1, {}))
        self.assertIn("no female body found", none.problems[0])


class WordsOrderTests(LoadOrderTests):
    """KID 5, the exposure keywords (CAEKD) and the words of Outfit Recognition Framework."""
    PLUGINS = f"*{CAEKD_ESP}\n*{ORF_ESP}\n*TheNewGentleman.esp\n*Wardrobe.esp\n"
    MAKE = staticmethod(make_words_order)

    def decided(self, family="", **more):
        outcome = armor.execute(self.options(dry_run=True, **more), self.found)
        return {d.outfit.name: words for d in outcome.decisions
                if (words := [k for k in d.keywords if not family or armor._family(k) == family])}

    def test_exposure(self):
        bare = ["ExposedNavel", "ExposedWaist"]
        self.assertEqual(self.decided(armor.CAEKD), {
            "Bikini": bare, "Black Bikini": bare, "Told Bikini": bare, "Named Bikini": bare,  # not the Marked Bikini
            "Odd Bikini": ["CoveredNipples", *bare, "CoveredGenitals"],  # nothing marks these two as clothes
            "Leotard": [f"Covered{part}" for part in PARTS],
            "Bra": ["CoveredNipples"], "Panties": ["CoveredGenitals"]})  # and nothing for piercings and restraints
        outfit = {o.name: o for o in self.found.all()}
        self.assertEqual(armor.shows(outfit["Mini"]), "covers chest, groin and butt, not thighs; open from below")
        self.assertEqual(armor.shows(outfit["Panties"]), "a separate piece, covers groin")
        self.assertIn("ExposedNavelM", self.found.offered(armor.CAEKD))
        got = self.decided(armor.CAEKD, by_hand={"0x907~wardrobe.esp": {"ExposedGenitals": True}})
        self.assertEqual(got["Panties"], ["ExposedGenitals"])

    def test_outfit_words(self):
        low = ["ORF_Revealing", "ORF_Cleavage"]
        self.assertEqual(self.decided(armor.ORF), {
            "Mini": ["ORF_ShortSkirt"],  # KID may not get as far as the line that goes by a piece of text
            "Bikini": low, "Odd Bikini": low, "Marked Bikini": low, "Black Bikini": low})  # not the two somebody described
        self.assertEqual(self.found.kid_files, 1)
        summary = "\n".join(armor.execute(self.options(dry_run=True), self.found).summary)
        self.assertIn(f"{armor.ORF}: 2 outfits tagged already", summary)

    def test_a_skirt_open_from_below_is_not_revealing_to_orf(self):
        outcome = armor.execute(self.options("below"), self.found)
        written = (outcome.out / self.found.kid_path).read_text(encoding="utf-8").splitlines()
        self.assertEqual(self.decided(armor.TNG)["Gown"], ["TNG_Revealing"])
        skirts = {"0x901~Wardrobe.esp", "0x902~Wardrobe.esp"}  # the kilt is called revealing by its name already
        [line] = [line for line in written if line.startswith(f"Keyword = {armor.OPEN_BELOW}|Armor|")]
        self.assertEqual(set(line.split("|")[2].split(",")), skirts)
        self.assertIn(f"ExclusiveGroup = {armor.OPEN_BELOW}|{armor.OPEN_BELOW},ORF_Revealing", written)
        self.assertNotIn(armor.OPEN_BELOW, " ".join(k for d in outcome.decisions for k in d.keywords))
        # Somebody who calls the skirt revealing is right.
        options = self.options(by_hand={"0x901~wardrobe.esp": {"ORF_Revealing": True}})
        decisions = [d for d in armor.execute(options, self.found).decisions if armor.only_from_below(d)]
        self.assertEqual([d.outfit.name for d in decisions], ["Mini"])

    def test_the_place_kid_reads(self):
        self.assertEqual((self.found.files.kid_version, self.found.kid_path), ((5, 0, 1), f"{armor.KID_FOLDER}/{armor.KID_FILE}"))
        [problem] = [p for p in self.found.problems if "KID" in p]
        self.assertIn("KID 5.0.1 only reads files in Data/KeywordItemDistributor, and 1 KID file of other mods is in", problem)
        self.assertIn("missing: Old_KID.ini. Update those mods", problem)
        # The same load order with the KID before: the file goes where that one looks, and moves along with an update.
        out = self.options("moves")
        with mock.patch.object(armor, "_version", lambda _dll: (4, 1, 0)):
            older = armor.scan([self.data])
        self.assertEqual((older.kid_path, sorted(older.files.kid), older.files.kid_unread),
                         (armor.KID_FILE, ["old_kid.ini", "words_kid.ini"], []))
        armor.execute(out, older)
        self.assertTrue((out.out / armor.KID_FILE).is_file())
        armor.execute(out, self.found)
        self.assertFalse((out.out / armor.KID_FILE).exists())
        self.assertTrue((out.out / armor.KID_FOLDER / armor.KID_FILE).is_file())

    def test_several_groups_of_filters(self):
        records = plugins.load([self.data / name for name in ("Skyrim.esm", CAEKD_ESP, ORF_ESP, "Wardrobe.esp")])
        path = Path(self.tmp.name, "groups_KID.ini")
        path.write_text("Keyword = X|Armor|ArmorCuirass+*Marked,ArmorCuirass+*Black,*Bra+-*Chastity\n", encoding="utf-8")
        given = kid.Distribution(records, kid.read_lines(path, records), lambda keyword: True)
        self.assertEqual({given.armors[i].name for i in given.holders["x"]}, {"Marked Bikini", "Black Bikini", "Bra"})


class FullOrderTests(LoadOrderTests):
    """All four mods: heels, bras and thongs, what TNG and SOS go by, and keywords picked by hand."""
    PLUGINS = f"*{SOS_ESM}\n*AND.esp\n*SLA.esp\n*TheNewGentleman.esp\n*Copies.esp\n*Wardrobe.esp\n"
    MAKE = staticmethod(make_full_order)
    TOP = ["AND_Bra", "AND_ArmorBottom_NoCover", "SLA_ArmorHalfNakedBikini"]

    def test_what_gets_which_keywords(self):
        self.assertEqual(self.decided(), {
            "Open Dress": [*self.TOP, "TNG_Revealing", "SOS_Revealing"],
            "Open Suit": [*self.TOP, "TNG_RevealingOnlyWomen", "SOS_Revealing"],  # a man wears trousers with it
            "Copied Dress": [*self.TOP, "TNG_Revealing", "SOS_Revealing"],        # TNG does not know the copy it has
            "Told Dress": self.TOP,                                               # has TNG's own TNG_Covering
            "Ini Dress": [*self.TOP, "SOS_Revealing"],
            "Chosen Dress": self.TOP,                                             # called covering in the game
            "Own Dress": self.TOP,                                                # takes the slot of the genitals
            "Small Bra": ["SLA_Brabikini"],
            "Small Thong": ["AND_Thong", "SLA_ThongT", "TNG_Covering"],
            "Chastity Belt": ["AND_Thong", "TNG_Covering"],
            "Pumps": ["SLA_KillerHeels"],
            "Pumps too": ["SLA_KillerHeels"],
            "Kilt": ["TNG_RevealingOnlyMen"],
            "Open Kilt": [*self.TOP, "TNG_Revealing", "SOS_Revealing"],
            "Two Kilts": ["TNG_Revealing"],
            "Skirt": ["TNG_RevealingOnlyWomen"],
            "Bathing Suit": ["AND_ArmorTop", "AND_Thong", "SLA_ArmorLewdLeotard"],
            "Smock": ["AND_ArmorTop", "AND_Thong", "SLA_ArmorHalfNaked", "TNG_RevealingOnlyWomen"],  # the same, but open from below
            "Leather Harness": ["AND_ArmorTop", "AND_Thong", "SLA_ArmorHalfNaked"],
            "Told Smock": ["AND_ArmorTop", "AND_Thong", "SLA_ArmorHalfNaked"],
            "Short Dress": ["AND_ArmorTop", "AND_Miniskirt", "AND_PelvicFlashRisk", "AND_AssFlashRisk", "SLA_MiniSkirt",
                            "TNG_RevealingOnlyWomen"],
            "Mini Dress": ["AND_ArmorTop", "AND_Miniskirt", "AND_PelvicFlashRiskHigh", "AND_AssFlashRiskHigh", "AND_Underwear",
                           "SLA_MiniSkirt"],
        })
        outfit = {o.name: o for o in self.found.outfits}
        self.assertEqual(armor.shows(outfit["Kilt"]), "covers chest, groin and butt; open from below on men")
        self.assertEqual(armor.shows(outfit["Short Dress"]),
                         "covers chest, groin and butt, not thighs; a short skirt; open from below on women")
        self.assertEqual((outfit["Short Dress"].skirt, outfit["Mini Dress"].skirt, outfit["Kilt"].skirt.length > armor.SHORT),
                         (coverage.Skirt(8, 5, False), coverage.Skirt(2, 5, True), True))
        self.assertIsNone(outfit["Open Dress"].skirt)  # the groin shows: nothing to measure
        self.assertEqual([armor.groin_words(outfit[name]) for name in ("Kilt", "Two Kilts", "Skirt")], [
            "On a man the groin is covered, but open from below.",
            "On women and men the groin is covered, but open from below.",
            "On a woman the groin is covered, but open from below. On a man the groin is covered."])

    def test_without_tng_keywords_a_man_keeps_his_trousers(self):
        got = self.decided(withheld=["TNG_Revealing", "TNG_RevealingOnlyWomen", "TNG_Covering"])
        self.assertEqual((got["Open Dress"][3:], got["Open Suit"][3:]), (["SOS_Revealing"], []))
        self.assertEqual(got["Open Kilt"][3:], ["SOS_Revealing"])

    def test_a_short_skirt_is_one_to_and_or_an_outfit_that_covers(self):
        """Its top, its curtains and what is under it go together: a top alone would bare the bottom."""
        rest = ["SLA_MiniSkirt", "TNG_RevealingOnlyWomen"]
        self.assertEqual(self.decided(withheld=["AND_Miniskirt"])["Short Dress"], rest)
        self.assertEqual(self.decided(withheld=["AND_Miniskirt"])["Mini Dress"], ["SLA_MiniSkirt"])
        self.assertEqual(self.decided(by_hand={"0x917~wardrobe.esp": {"AND_Miniskirt": False}})["Short Dress"], rest)
        self.assertEqual(self.decided(withheld=["SLA_MiniSkirt", "AND_PelvicFlashRisk"])["Short Dress"],
                         ["AND_ArmorTop", "AND_Miniskirt", "AND_AssFlashRisk", "TNG_RevealingOnlyWomen"])
        report = "\n".join(armor.execute(self.options(dry_run=True), self.found).report)
        self.assertIn("      The skirt ends 2 units below the crotch, with something worn under it.", report)

    def test_why_an_item_gets_nothing(self):
        try:
            from slsbpatcher import armorgui
        except ImportError as error:  # no tkinter
            self.skipTest(f"no window here: {error}")
        page = SimpleNamespace(scanned=self.found)
        outfit = {o.name: o for o in self.found.all()}

        def why(item):
            return armorgui.ArmorPage.why_not(page, item)
        self.assertEqual(why(outfit["Robe"]), "nothing, a covering outfit needs none")
        self.assertEqual(why(outfit["Flats"]), "nothing; right-click to pick keywords")
        self.assertEqual([armor.away_words(outfit[name], self.found) for name in ("Flats", "Pumps", "Robe")],
                         ["Worn away from the torso: such a piece gets no keyword, except shoes with high heels.", "", ""])
        self.assertEqual(why(outfit["Teen Dress"]), "nothing")  # the reason is what was measured: never tagged
        # A keyword of one mod is no reason for the others: they still go by what was measured.
        self.assertEqual(why(outfit["Told Robe"]), "nothing, a covering outfit needs none; has TNG_Covering")
        bare = dict.fromkeys(coverage.REGIONS, 0.0)
        told = armor.Outfit(outfit["Robe"].armor, "", [], measured=coverage.Measured(bare, bare, True), tags={"TNG_Covering": "x"})
        self.assertEqual(why(told), "nothing more; has TNG_Covering")
        told.tags = {}
        self.assertEqual(why(told), "nothing, turned off in the options")
        told.tags = dict.fromkeys(("TNG_Covering", "SOS_Revealing", "EroticArmor", "AND_Bra"), "x")
        self.assertEqual(why(told), "left as it is, has AND_Bra, EroticArmor, SOS_Revealing, TNG_Covering")

    def test_the_file_names_the_mods_own_keywords(self):
        """KID takes the last keyword of a name, here the armor mod's copy."""
        outcome = armor.execute(self.options("refs"), self.found)
        path = outcome.out / armor.KID_FOLDER / armor.KID_FILE  # KID does not say its version, and there are no files to go by
        written = path.read_text(encoding="utf-8")
        self.assertNotIn(armor.OPEN_BELOW, written)  # only ORF needs that
        self.assertIn("Keyword = 0xFFF~TheNewGentleman.esp|Armor|", written)
        self.assertIn(f"Keyword = 0x12DB~{SOS_ESM}|Armor|", written)
        self.assertIn("Keyword = TNG_Covering|Armor|", written)
        records = plugins.load([self.data / name for name in self.found.files.order])
        given = kid.Distribution(records, kid.read_lines(path, records), lambda keyword: True)
        got = {given.armors[i].name: set(keywords) for i, keywords in given.added.items()}
        self.assertEqual({name: got[name] for name in got if name != "Copied Dress"},
                         {d.outfit.name: {k.lower() for k in d.keywords} for d in outcome.decisions if d.outfit.name != "Copied Dress"})

    def test_picked_by_hand(self):
        outfit = {o.name: o for o in self.found.all()}
        options = self.options(dry_run=True)

        def pick(name, keyword, on):
            armor.pick(outfit[name], self.found, options, keyword, on)
            return armor.decide(outfit[name], self.found, options)
        self.assertEqual(pick("Robe", "Elegant", True), ["Elegant"])  # any keyword, on an item that gets none
        self.assertEqual(pick("Robe", "Elegant", False), [])
        self.assertEqual(options.by_hand, {})  # back to the measurement: nothing to remember
        self.assertEqual(pick("Open Dress", "EroticArmor", True),  # one of a kind, so it takes the other's place
                         ["AND_Bra", "AND_ArmorBottom_NoCover", "TNG_Revealing", "SOS_Revealing", "EroticArmor"])
        self.assertEqual(pick("Open Dress", "SLA_ArmorHalfNakedBikini", True), [*self.TOP, "TNG_Revealing", "SOS_Revealing"])
        self.assertEqual(options.by_hand, {})
        # TNG goes by the SOS keyword where it finds none of its own, so "not revealing" takes both.
        self.assertEqual(pick("Open Suit", "TNG_RevealingOnlyWomen", False), self.TOP)
        self.assertEqual(options.by_hand, {"0x902~wardrobe.esp": {"TNG_RevealingOnlyWomen": False}})
        self.assertEqual(pick("Open Suit", "TNG_Covering", True), [*self.TOP, "TNG_Covering"])
        self.assertEqual(pick("Pumps", "SLA_KillerHeels", False), [])
        self.assertEqual(pick("Told Dress", "TNG_Covering", True), self.TOP)  # it has that one

        options.by_hand |= {"0x1~gone.esp": {"Elegant": True}, "0x900~wardrobe.esp": {"No_Such": True}}
        outcome = armor.execute(options, self.found)
        self.assertEqual((outcome.not_there, outcome.problems), (["0x1~gone.esp", "No_Such"], []))
        self.assertIn("Set by hand, but not in this load order: 0x1~gone.esp, No_Such", "\n".join(outcome.report))

    def test_one_keyword_taking_the_place_of_another(self):
        self.assertEqual(self.decided(withheld=["SLA_ArmorLewdLeotard"])["Bathing Suit"][2:], ["SLA_ArmorHalfNaked"])
        suit = next(o for o in self.found.outfits if o.name == "Bathing Suit")
        options = self.options(dry_run=True)

        def pick(keyword, on):
            armor.pick(suit, self.found, options, keyword, on)
            return armor.decide(suit, self.found, options)[2:]
        self.assertEqual(pick("SLA_ArmorLewdLeotard", False), ["SLA_ArmorHalfNaked"])
        self.assertEqual(pick("SLA_ArmorHalfNaked", False), [])  # neither of them
        self.assertEqual(pick("SLA_ArmorLewdLeotard", True), ["SLA_ArmorLewdLeotard"])
        self.assertEqual(options.by_hand, {})
        self.assertEqual(pick("SLA_ArmorHalfNaked", True), ["SLA_ArmorHalfNaked"])
        self.assertEqual(pick("SLA_ArmorLewdLeotard", True), ["SLA_ArmorLewdLeotard"])
        self.assertEqual(options.by_hand, {})

    def test_no_keywords_for_children_whoever_asks(self):
        outcome = armor.execute(self.options(dry_run=True, by_hand={"0x908~wardrobe.esp": {"Elegant": True}}), self.found)
        self.assertNotIn("Teen Dress", [d.outfit.name for d in outcome.decisions])
        self.assertIn("never tagged", " ".join(outcome.problems))

    def test_window(self):
        try:
            import tkinter
            root = tkinter.Tk()
        except Exception as error:  # no tkinter, or no display
            self.skipTest(f"no window here: {error}")
        from slsbpatcher import armorgui, gui
        root.withdraw()
        failed, saved = [], []
        key = "0x901~wardrobe.esp"
        # A dialog of a window that is not shown never shows either.
        still = {name: lambda *a: None for name in ("wait_visibility", "wait_window", "grab_set")}
        with mock.patch.object(gui, "_load_settings", lambda: {"armor_by_hand": {"0x90e~wardrobe.esp": {"Elegant": True}}}), \
                mock.patch.object(gui, "_save_settings", saved.append), mock.patch.multiple(tkinter.Toplevel, **still):
            app = gui.App(root, [self.data])
            self.addCleanup(gc.collect)  # here, not in a later test's worker thread: Tk's variables die where they were made
            root.report_callback_exception = lambda *a: failed.append(a)
            page = app.armor

            def wait(until):
                end = time.time() + 30
                while time.time() < end and not (until() and not app.busy and not app.pending and not app._preview_job):
                    root.update()
                    time.sleep(0.01)
                self.assertTrue(until(), app.status_var.get())

            def labels(menu):
                return {menu.entrycget(i, "label"): i for i in range(menu.index("end") + 1) if menu.type(i) != "separator"}

            def submenu(name):
                menu = page.keyword_menu(page.outfit(key))
                return menu.nametowidget(menu.entrycget(labels(menu)[name], "menu"))
            try:
                app.pages.select(1)
                wait(lambda: page.outcome)
                self.assertEqual(page.outfits_tree.set("0x90e~wardrobe.esp", "status"), "Elegant  (set by hand)")
                self.assertEqual(list(labels(page.keyword_menu(page.outfit(key)))),
                                 [*armor.FAMILIES[:4], "All keywords...", "Back to what was measured"])
                clothes = submenu(armor.SLA)
                clothes.invoke(labels(clothes)["SLA_ThongT"])
                wait(lambda: page.by_hand.get(key) == {"SLA_ThongT": True})
                self.assertIn("SLA_ThongT  (set by hand)", page.outfits_tree.set(key, "status"))
                page.set_outfit(key, False)
                clothes = submenu(armor.SLA)
                clothes.invoke(labels(clothes)["SLA_Collar"])  # asking for a keyword ticks the item
                self.assertTrue(page.outfit_on(key))
                menu = page.keyword_menu(page.outfit(key))
                menu.invoke(labels(menu)["Back to what was measured"])
                self.assertNotIn(key, page.by_hand)
                has = page.keyword_menu(page.outfit("0x904~wardrobe.esp"))
                has = has.nametowidget(has.entrycget(labels(has)[armor.TNG], "menu"))
                self.assertEqual(has.entrycget(labels(has)["TNG_Covering  (has it)"], "state"), "disabled")

                view = page.preview
                view.turn_to(-90, -500)
                self.assertEqual((view.turn, view.tilt, view._seen_from(270)), (270, -90, "left side, from below"))
                view.turn_to(0, 0)
                view._grab(mock.Mock(x=100, y=100))
                view._pull(mock.Mock(x=100, y=140))  # pulled down, the figure leans over: seen from above
                self.assertEqual((view.turn, view.tilt, view._seen_from(180)), (0, 20, "back, from above"))

                dialog = armorgui.KeywordsDialog(page, page.outfit(key))
                self.assertFalse(dialog.tree.exists("Elegant"))  # not one of the four mods': only a search finds it
                dialog.search_var.set("elega")
                self.assertEqual(dialog.tree.get_children(), ("Elegant",))
                dialog.toggle("Elegant")
                dialog.search_var.set("processed")
                self.assertEqual(dialog.tree.get_children(), ())
                self.assertNotIn(key, page.by_hand)
                dialog.ok()
                self.assertEqual(page.by_hand[key], {"Elegant": True})
                wait(lambda: any("Elegant" in d.keywords for d in page.outcome.decisions if d.outfit.key == key))

                options = gui.OptionsDialog(app)
                self.assertEqual(options.keywords.tree.set("SLA_KillerHeels", "items"), "2 items")
                self.assertEqual(options.keywords.tree.set("AND_Underwear", "items"), "1 item")  # under the mini dress
                self.assertEqual(options.keywords.tree.set("AND_ArmorBottom", "items"), "0 items")
                self.assertEqual(options.keywords.tree.set(armor.ORF, "items"), "not installed")
                options.keywords.toggle(armor.TNG)
                options.keywords.toggle("SLA_KillerHeels")
                self.assertEqual(options.keywords.tree.set(armor.SLA, "when"), "7 of 8 keywords given out")
                options.keywords.toggle(armor.SLA)  # some are on: all off, then all on
                options.keywords.toggle(armor.SLA)
                self.assertEqual(page.withheld, set())
                self.assertEqual(options.language_var.get(), "Same as Windows")  # nothing saved yet
                options.language_var.set("简体中文 zh_CN")
                options._ok()
                self.assertEqual((options.result, page.withheld), ("preview", {name for name, _ in armor.MEASURED[armor.TNG]}))
                self.assertEqual(saved[-1]["language"], "zh_CN")
                app._changed()
                wait(lambda: not any(k.startswith("TNG_") for d in page.outcome.decisions for k in d.keywords))
                options = gui.OptionsDialog(app)  # before a restart: the choice made, and the way back
                self.assertEqual(options.language_var.get(), "简体中文 zh_CN")
                options.language_var.set("Same as Windows")
                options._ok()
                self.assertNotIn("language", saved[-1])
            finally:
                app._close()
        self.assertEqual(failed, [])
        self.assertEqual(saved[-1]["armor_keywords_off"], sorted(name for name, _ in armor.MEASURED[armor.TNG]))
        self.assertEqual(saved[-1]["armor_by_hand"], {"0x90e~wardrobe.esp": {"Elegant": True}, key: {"Elegant": True}})


class HairOrderTests(LoadOrderTests):
    """Skyrim Pubic Hair: its two keywords, on outfits and on separate pieces, beside Outfit Recognition Framework."""
    PLUGINS = f"*{SPH_ESP}\n*{ORF_ESP}\n*Copies.esp\n*Closet.esp\n"
    MAKE = staticmethod(make_hair_order)
    BOTH = ["SPH_Revealing_Pubis", "SPH_Revealing_Armpits"]

    def test_what_gets_which_keywords(self):
        self.assertEqual(self.decided(), {
            "Tank Top": ["SPH_Revealing_Armpits"],
            "Gown": self.BOTH,                                           # nothing under it, and it stands off the arms
            "Nude Suit": [*self.BOTH, "ORF_Revealing", "ORF_NearlyNaked"],
            "Bikini": ["SPH_Revealing_Armpits", "ORF_Revealing"],
            "Half Told Suit": ["SPH_Revealing_Armpits", "ORF_NearlyNaked"],  # has the other one, which ORF took for revealing
            "Named Top": ["SPH_Revealing_Armpits"],
            "Garter Belt": ["SPH_Revealing_Pubis"], "Bra": ["SPH_Revealing_Pubis"],  # in slots where hair would go
            "Bracelet": ["SPH_Revealing_Armpits"], "Chains": self.BOTH,
            "Belted Suit": ["SPH_Revealing_Armpits", "ORF_Revealing", "ORF_NearlyNaked"],  # the band lies in the pubic hair
        })  # not the robe and the kilt with sleeves, the panties, the arm bands, and the top somebody tagged
        outfit = {o.name: o for o in self.found.all()}
        self.assertEqual((outfit["Kilt"].whole, outfit["Gown"].whole), ("covered", "skirt"))  # briefs for slot 52: she wears them
        # Nor what is cut close under the arm, or a chain across the pubis: bare to the eye, with cloth in the hair.
        self.assertEqual((outfit["Vest"].open("armpits"), outfit["Vest"].in_hair("armpits")), (True, True))
        self.assertEqual([armor.hair_words(outfit[name]) for name in ("Vest", "Hip Chain", "Belted Suit", "Gown", "Robe")],
                         ["Cloth lies where armpit hair grows.", "Cloth lies where pubic hair grows.",
                          "Cloth lies where pubic hair grows.", "", ""])
        self.assertEqual(outfit["Vest"].whole, "")  # nothing to gain from looking under it
        self.assertEqual(armor.shows(outfit["Gown"]), "covers chest, groin and butt, not armpits; open from below on women")
        self.assertFalse(outfit["Scarf"].measured)  # no slot of SPH's: nothing to measure it for
        # A harness neither, and it is worn where somebody would ask why: the preview says which slots count.
        self.assertEqual((outfit["Harness"].measured, armor.shows(outfit["Harness"])), (None, "a separate piece, not measured"))
        self.assertEqual([armor.slot_words(outfit[name]) for name in ("Harness", "Robe", "Chains")],
                         ["slot 58 (arms, under)", "slot 32 (body)", "slots 49 (pelvis) and 59 (arms)"])
        self.assertEqual(armor.slot_words(outfit["Scarf"]), "slot 45 (neck)")
        # And where SPH does look, a piece that covers the place says that the hair stays under it.
        hidden = ["This piece covers the groin, so Skyrim Pubic Hair hides its hair under it.",
                  "This piece covers the armpits, so Skyrim Pubic Hair hides its hair under it."]
        self.assertEqual([armor.hidden_hair_words(outfit[name]) for name in ("Panties", "Arm Bands", "Garter Belt", "Harness", "Robe")],
                         [*hidden, "", "", ""])
        self.assertEqual(armor.hidden_hair_words(outfit["Panties"], given=["SPH_Revealing_Pubis"]), "")  # by hand: it shows
        away = "Worn away from the torso: such a piece gets no keyword."  # no keyword for heels in this load order
        self.assertEqual([armor.away_words(outfit[name], self.found) for name in ("Scarf", "Harness", "Garter Belt", "Robe")],
                         [away, "", "", ""])
        with mock.patch.object(outfit["Scarf"], "note", "its mesh is not in the load order"), \
                mock.patch.object(outfit["Harness"], "note", "its mesh is not in the load order"):  # that is the reason then
            self.assertEqual((armor.away_words(outfit["Scarf"], self.found), armor.sph_slot_words(outfit["Harness"])), ("", ""))
        self.assertEqual(sorted(armor.SLOT_NAMES), list(range(30, 62)))  # every slot an armor can take
        asked = "Skyrim Pubic Hair looks only at slots 32, 49, 52, 56, 59 and 61: this piece never hides its hair."
        self.assertEqual(sorted(armor.PUBIS_SLOTS | armor.ARMPIT_SLOTS), [32, 49, 52, 56, 59, 61])  # as the sentence says
        self.assertEqual([armor.sph_slot_words(outfit[name]) for name in ("Harness", "Scarf", "Garter Belt", "Bracelet", "Robe")],
                         [asked, "", "", "", ""])  # not for a scarf, far from any hair, and not where SPH does look
        self.assertEqual(self.found.offered(armor.SPH), ["SPH_Revealing_Armpits", "SPH_Revealing_Pubis"])
        summary = armor.execute(self.options(dry_run=True), self.found).summary
        self.assertIn(f"  {armor.SPH}: 0 outfits tagged already and left as they are.", summary)

    def test_turned_off_and_picked_by_hand(self):
        from slsbpatcher import cli
        both = cli._withheld("sph")
        self.assertEqual((both, cli._withheld("SPH_Revealing_Armpits")), (self.BOTH, ["SPH_Revealing_Armpits"]))
        got = self.decided(withheld=both)
        self.assertEqual(set(got), {"Nude Suit", "Bikini", "Half Told Suit", "Belted Suit"})
        self.assertFalse(any(armor._family(name) == armor.SPH for names in got.values() for name in names))
        self.assertEqual(self.decided(withheld=["SPH_Revealing_Pubis"])["Gown"], ["SPH_Revealing_Armpits"])
        got = self.decided(by_hand={"0x900~closet.esp": {"SPH_Revealing_Pubis": True}, "0x901~closet.esp": {"SPH_Revealing_Armpits": False}})
        self.assertEqual((got["Robe"], "Tank Top" in got), (["SPH_Revealing_Pubis"], False))
        asked = armor.execute(self.options(dry_run=True, by_hand={"0x908~closet.esp": {"SPH_Revealing_Armpits": True}}), self.found)
        self.assertNotIn("Teen Tank Top", [d.outfit.name for d in asked.decisions])  # never, whoever asks
        self.assertIn("never tagged", " ".join(asked.problems))

    def test_what_only_lets_hair_show_is_not_revealing_to_orf(self):
        outcome = armor.execute(self.options("hair"), self.found)
        written = (outcome.out / self.found.kid_path).read_text(encoding="utf-8").splitlines()
        [line] = [line for line in written if line.startswith(f"Keyword = {armor.HAIR_ONLY}|Armor|")]
        self.assertEqual({d.outfit.name for d in outcome.decisions if armor.only_hair(d)},
                         {"Tank Top", "Gown", "Garter Belt", "Bra", "Bracelet", "Chains"})  # the named top is revealing to ORF already
        self.assertEqual(len(line.split("|")[2].split(",")), 6)
        self.assertIn(f"ExclusiveGroup = {armor.HAIR_ONLY}|{armor.HAIR_ONLY},ORF_Revealing", written)
        self.assertNotIn("revealing", armor.HAIR_ONLY.lower())  # ORF would take the keyword itself for one
        self.assertNotIn(armor.OPEN_BELOW, "\n".join(written))
        # SPH goes by the name, so any record of it would do: the file names the one of its own mod.
        self.assertIn(f"Keyword = 0x800~{SPH_ESP}|Armor|", "\n".join(written))
        self.assertIn("Keyword = SPH_Revealing_Armpits|Armor|", "\n".join(written))
        # Somebody who calls the top revealing is right, and without ORF's keyword there is nothing to keep away.
        options = self.options(dry_run=True, by_hand={"0x901~closet.esp": {"ORF_Revealing": True}})
        self.assertNotIn("Tank Top", [d.outfit.name for d in armor.execute(options, self.found).decisions if armor.only_hair(d)])

    def test_both_guards_share_one_group(self):
        gown, top = (next(o for o in self.found.outfits if o.name == name) for name in ("Gown", "Tank Top"))
        skirt = armor.Outfit(gown.armor, "", [], measured=gown.measured, women="skirt", men="skirt")
        decisions = [armor.Decision(skirt, ["TNG_Revealing", *self.BOTH]), armor.Decision(top, ["SPH_Revealing_Armpits"])]
        self.assertEqual([(armor.only_from_below(d), armor.only_hair(d)) for d in decisions], [(True, False), (False, True)])
        written = armor.kid_file(decisions, self.found).splitlines()
        self.assertIn(f"Keyword = {armor.OPEN_BELOW}|Armor|0x902~Closet.esp", written)
        self.assertIn(f"Keyword = {armor.HAIR_ONLY}|Armor|0x901~Closet.esp", written)
        self.assertEqual(written[-1], f"ExclusiveGroup = {armor.OPEN_BELOW}|{armor.OPEN_BELOW},{armor.HAIR_ONLY},ORF_Revealing")
        # Every plugin has a line of its own, however many items a load order holds.
        other = armor.Outfit(plugins.Armor((0x800, "other.esp"), "Other.esp", "Other.esp", slots=top.armor.slots), "", [],
                             measured=top.measured)
        written = armor.kid_file([*decisions, armor.Decision(other, ["SPH_Revealing_Armpits"])], self.found).splitlines()
        self.assertEqual([line for line in written if line.startswith(f"Keyword = {armor.HAIR_ONLY}|")],
                         [f"Keyword = {armor.HAIR_ONLY}|Armor|0x901~Closet.esp", f"Keyword = {armor.HAIR_ONLY}|Armor|0x800~Other.esp"])
        self.assertEqual(sum(line.startswith("ExclusiveGroup") for line in written), 1)

    def test_why_an_item_gets_nothing(self):
        try:
            from slsbpatcher import armorgui
        except ImportError as error:  # no tkinter
            self.skipTest(f"no window here: {error}")
        page = SimpleNamespace(scanned=self.found)
        outfit = {o.name: o for o in self.found.all()}
        self.assertEqual(armorgui.ArmorPage.why_not(page, outfit["Robe"]), "nothing, a covering outfit needs none")
        self.assertEqual(armorgui.ArmorPage.why_not(page, outfit["Tank Top"]), "nothing, turned off in the options")
        self.assertEqual(armorgui.ArmorPage.why_not(page, outfit["Told Tank Top"]),
                         "nothing, a covering outfit needs none; has ORF_Revealing, SPH_Revealing_Armpits")

    def test_the_preview_says_where_cloth_lies_in_the_hair(self):
        try:
            import tkinter
            root = tkinter.Tk()
        except Exception as error:  # no tkinter, or no display
            self.skipTest(f"no window here: {error}")
        from slsbpatcher import gui
        root.withdraw()
        failed = []
        with mock.patch.object(gui, "_load_settings", dict), mock.patch.object(gui, "_save_settings", lambda _settings: None):
            app = gui.App(root, [self.data])
            self.addCleanup(gc.collect)  # here, not in a later test's worker thread: Tk's variables die where they were made
            root.report_callback_exception = lambda *a: failed.append(a)
            page = app.armor
            try:
                app.pages.select(1)
                end = time.time() + 30
                while time.time() < end and not (page.outcome and not app.busy and not app.pending):
                    root.update()
                    time.sleep(0.01)
                self.assertTrue(page.outcome, app.status_var.get())
                key = {o.name: o.key for o in page.scanned.all()}
                said = {}
                for name in ("Vest", "Belted Suit", "Gown", "Harness", "Scarf", "Panties"):
                    page.preview.key = key[name]
                    page.preview._load()
                    first, *said[name] = page.preview.detail.cget("text").splitlines()
                    said[name].insert(0, first.partition(", ")[2])  # after the item's id: where it is worn
                    self.assertIn("armpits", page.preview.shares)  # the tenth column
            finally:
                app._close()
        self.assertEqual(failed, [])
        self.assertEqual(said["Vest"], ["slot 32 (body)", "nothing, a covering outfit needs none",
                                        "Cloth lies where armpit hair grows."])
        self.assertEqual(said["Belted Suit"], ["slot 32 (body)", "all bare: SPH_Revealing_Armpits, ORF_Revealing, ORF_NearlyNaked",
                                               "Cloth lies where pubic hair grows."])
        self.assertEqual(said["Gown"][2:], ["On a woman the groin is covered, but open from below."])
        self.assertEqual(said["Panties"], ["slot 52 (pelvis, under)", "nothing; right-click to pick keywords",
                                           "This piece covers the groin, so Skyrim Pubic Hair hides its hair under it."])
        self.assertEqual(said["Scarf"], ["slot 45 (neck)", "nothing; right-click to pick keywords",
                                         "Worn away from the torso: such a piece gets no keyword."])
        self.assertEqual(said["Harness"], ["slot 58 (arms, under)", "nothing; right-click to pick keywords",
                                           "Skyrim Pubic Hair looks only at slots 32, 49, 52, 56, 59 and 61: "
                                           "this piece never hides its hair."])

    def test_measurements_are_kept(self):
        with mock.patch.object(coverage, "look", side_effect=AssertionError("measured again")):
            again = armor.scan([self.data])
        self.assertEqual([(o.name, o.measured, o.whole) for o in again.all()], [(o.name, o.measured, o.whole) for o in self.found.all()])


if __name__ == "__main__":
    unittest.main()
