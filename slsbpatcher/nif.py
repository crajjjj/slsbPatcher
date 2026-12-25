"""Reads the skinned shapes of a Skyrim mesh and puts them into the skeleton's rest pose.

Read only: the vertex positions, the triangles, and whether a shape is skin, cloth, see-through
or not drawn at all. Special Edition shapes keep their vertices in NiSkinPartition, Legendary Edition
ones (many older mods still ship them) in NiTriShapeData and their weights in NiSkinData.
"""
from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass

import numpy as np

HAS_SKIN = 0x40
SKIN_TINT = 5  # BSLightingShaderProperty type of body and hand skin
SEE_THROUGH = 0.6  # a blended shape with a lower alpha than this covers nothing


class NifError(Exception):
    pass


@dataclass
class Shape:
    name: str
    positions: np.ndarray  # n x 3, rest pose
    triangles: np.ndarray  # m x 3
    skin: bool
    see_through: bool


def _inverse(rotation: np.ndarray, translation: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    inverse = np.linalg.inv(rotation)
    return inverse, -inverse @ translation


class Nif:
    def __init__(self, data: bytes):
        self.data = data
        try:
            self._header(data)
        except (struct.error, IndexError, ValueError) as error:
            raise NifError(f"damaged mesh, {error}") from error

    def _header(self, d: bytes) -> None:
        at = d.index(b"\n", 0, 100) + 1 + 9
        count, version = struct.unpack_from("<II", d, at)
        at += 8
        if version not in (83, 100):
            raise NifError(f"not a Skyrim mesh (version {version})")
        for _ in range(3):
            at += 1 + d[at]
        kinds, at = struct.unpack_from("<H", d, at)[0], at + 2
        types = []
        for _ in range(kinds):
            n, = struct.unpack_from("<I", d, at)
            types.append(d[at + 4:at + 4 + n].decode("latin1"))
            at += 4 + n
        self.kinds = [types[i & 0x7FFF] for i in struct.unpack_from(f"<{count}H", d, at)]
        at += 2 * count
        sizes = struct.unpack_from(f"<{count}I", d, at)
        at += 4 * count
        strings, _ = struct.unpack_from("<II", d, at)
        at += 8
        self.strings = []
        for _ in range(strings):
            n, = struct.unpack_from("<I", d, at)
            self.strings.append(d[at + 4:at + 4 + n].decode("latin1"))
            at += 4 + n
        at += 4 + 4 * struct.unpack_from("<I", d, at)[0]
        self.blocks = []
        for size in sizes:
            self.blocks.append(memoryview(d)[at:at + size])
            at += size

    def _string(self, index: int) -> str:
        return self.strings[index] if 0 <= index < len(self.strings) else ""

    def _object(self, block: int) -> tuple[str, int, int]:
        """An NiAVObject's name, its flags, and where its own data starts."""
        b = self.blocks[block]
        name, extra = struct.unpack_from("<iI", b)
        at = 8 + 4 * extra + 4
        return self._string(name), struct.unpack_from("<I", b, at)[0], at + 4 + 52 + 4

    def _skin(self, block: int):
        """Bone names, their binds (skin space to bone space) and the partition block."""
        b = self.blocks[block]
        data, partition, _, count = struct.unpack_from("<3iI", b)
        names = [self._string(struct.unpack_from("<i", self.blocks[ref])[0]) if 0 <= ref < len(self.blocks) else ""
                 for ref in struct.unpack_from(f"<{count}i", b, 16)]
        d, binds = self.blocks[data], []
        bones, weighted = struct.unpack_from("<IB", d, 52)
        at = 57
        for _ in range(bones):
            f = struct.unpack_from("<13f", d, at)
            binds.append((np.array(f[:9]).reshape(3, 3) * f[12], np.array(f[9:12])))
            n, = struct.unpack_from("<H", d, at + 68)
            at += 70 + (6 * n if weighted else 0)
        return names, binds, partition

    def _slots(self, block: int) -> list[int]:
        """The body slot each part of a shape is marked for; empty if the shape names none."""
        if self.kinds[block] != "BSDismemberSkinInstance":
            return []
        b = self.blocks[block]
        at = 16 + 4 * struct.unpack_from("<I", b, 12)[0]
        count, = struct.unpack_from("<I", b, at)
        return [slot for _, slot in struct.iter_unpack("<2H", b[at + 4:at + 4 + 4 * count])]

    def _partition(self, block: int):
        """The shape's vertex bytes, bytes per vertex, vertex layout and the triangles of each part."""
        b = self.blocks[block]
        parts, size, stride, layout = struct.unpack_from("<3IQ", b)
        vertices, at, triangles = b[20:20 + size], 20 + size, []
        for _ in range(parts):
            nv, nt, nb, ns, nw = struct.unpack_from("<5H", b, at)
            at += 10 + 2 * nb
            at += 1 + (2 * nv if b[at] else 0)
            at += 1 + (4 * nv * nw if b[at] else 0)
            strips = struct.unpack_from(f"<{ns}H", b, at)
            at += 2 * ns
            at += 1 + ((2 * sum(strips) if ns else 6 * nt) if b[at] else 0)
            at += 1 + (nv * nw if b[at] else 0)
            at += 10  # level of detail, global buffer, vertex layout again
            triangles.append(np.frombuffer(b, "<u2", 3 * nt, at).reshape(-1, 3))
            at += 6 * nt
        return vertices, stride, layout, triangles

    def _look(self, shader: int, alpha: int) -> tuple[bool, bool]:
        """(is skin, is see-through) from the shape's shader and alpha blocks."""
        if self.kinds[shader] != "BSLightingShaderProperty":
            return False, True  # effect shaders draw glows and smoke, not cloth
        b = self.blocks[shader]
        kind, _, extra = struct.unpack_from("<IiI", b)
        at = 12 + 4 * extra + 4 + 8 + 16
        textures, = struct.unpack_from("<i", b, at)
        opacity, = struct.unpack_from("<f", b, at + 24)
        texture = ""  # the first one's file name; not its path: clothes have a "blacksmithfemalebody.dds"
        if 0 <= textures < len(self.blocks) and self.kinds[textures] == "BSShaderTextureSet":
            t = self.blocks[textures]
            if struct.unpack_from("<i", t)[0] > 0:
                n, = struct.unpack_from("<I", t, 4)
                texture = re.split(r"[\\/]", bytes(t[8:8 + n]).decode("latin1").lower())[-1]
        skin = kind == SKIN_TINT or texture.startswith(("femalebody", "malebody"))
        if "tattoo" in texture:  # painted on the skin
            return False, True
        blended = False
        if 0 <= alpha < len(self.blocks) and self.kinds[alpha] == "NiAlphaProperty":
            a = self.blocks[alpha]
            blended = bool(struct.unpack_from("<H", a, 8 + 4 * struct.unpack_from("<I", a, 4)[0] + 4)[0] & 1)
        return skin, blended and opacity < SEE_THROUGH

    def heel(self) -> float:
        """How far these shoes lift the wearer, in game units; 0 for flat ones. RaceMenu reads a
        number named HH_OFFSET, or a text named SDTA with a move of the whole skeleton."""
        best = 0.0
        try:
            for kind, block in zip(self.kinds, self.blocks):
                if kind == "NiFloatExtraData":
                    name, value = struct.unpack_from("<if", block)
                    if self._string(name).upper() == "HH_OFFSET":
                        best = max(best, value)
                elif kind == "NiStringExtraData":
                    name, value = struct.unpack_from("<2i", block)
                    if self._string(name).upper() == "SDTA":
                        best = max([best] + [float(move["pos"][2]) for move in json.loads(self._string(value))
                                             if move.get("name") == "NPC"])
        except (struct.error, ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            raise NifError(f"damaged mesh, {error}") from error
        return round(best, 1)

    def _drawn(self):
        """Every skinned shape that is drawn: (block, name, skin instance, shader, alpha)."""
        for block, kind in enumerate(self.kinds):
            if kind not in ("BSTriShape", "BSSubIndexTriShape", "NiTriShape"):
                continue
            b = self.blocks[block]
            name, flags, at = self._object(block)
            if kind == "NiTriShape":  # data, skin, materials, shader, alpha
                skin, = struct.unpack_from("<i", b, at + 4)
                shader, alpha = struct.unpack_from("<2i", b, at + 12 + 8 * struct.unpack_from("<I", b, at + 8)[0] + 5)
            else:                     # bounds, skin, shader, alpha
                skin, shader, alpha = struct.unpack_from("<3i", b, at + 16)
            # No shader: a physics helper. Bit 0: hidden.
            if skin >= 0 and shader >= 0 and not flags & 1:
                yield block, name, skin, shader, alpha

    def bones(self) -> dict[str, tuple[np.ndarray, np.ndarray]]:
        """Bone name -> its place in the rest pose (rotation, translation), from the skin binds."""
        try:
            out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
            for _, _, skin, _, _ in self._drawn():
                names, binds, _ = self._skin(skin)
                for name, bind in zip(names, binds):
                    if name not in out:
                        out[name] = _inverse(*bind)
            return out
        except (struct.error, IndexError, ValueError, np.linalg.LinAlgError) as error:
            raise NifError(f"damaged mesh, {error}") from error

    def shapes(self, rest: dict[str, tuple[np.ndarray, np.ndarray]], taken: int = 0) -> list[Shape]:
        """The drawn skinned shapes, each vertex moved by its bones into the rest pose `rest`. The
        game does not draw what is marked for a slot that something else has `taken`."""
        try:
            return [self._shape(rest, taken, *drawn) for drawn in self._drawn()]
        except (struct.error, IndexError, ValueError, np.linalg.LinAlgError) as error:
            raise NifError(f"damaged mesh, {error}") from error

    def _shape(self, rest, taken: int, block: int, name: str, skin: int, shader: int, alpha: int) -> Shape:
        names, binds, partition = self._skin(skin)
        slots = self._slots(skin) if taken else []
        if self.kinds[block] == "NiTriShape":
            positions, triangles, weights, bones = self._old_shape(block, skin)
            if set(slots) == {taken}:
                triangles = triangles[:0]
            self._pose(rest, names, binds, positions, weights, bones)
            return Shape(name, positions, triangles, *self._look(shader, alpha))
        raw, stride, layout, parts = self._partition(partition)
        if len(slots) == len(parts):
            parts = [part for part, slot in zip(parts, slots) if slot != taken]
        triangles = np.concatenate(parts) if parts else np.zeros((0, 3), "<u2")
        count = len(raw) // stride if stride else 0
        rows = np.frombuffer(raw, np.uint8, count * stride).reshape(count, stride)
        positions = rows[:, :12].copy().view("<f4").reshape(count, 3)
        triangles = triangles[(triangles < count).all(axis=1)].astype(np.int64)
        if layout >> 44 & HAS_SKIN and count:
            at = (layout >> 28 & 0xF) * 4
            weights = rows[:, at:at + 8].copy().view("<f2").reshape(count, 4).astype(np.float32)
            bones = rows[:, at + 8:at + 12].astype(np.int64)
            self._pose(rest, names, binds, positions, weights, bones)
        return Shape(name, positions, triangles, *self._look(shader, alpha))

    @staticmethod
    def _pose(rest, names, binds, positions, weights, bones) -> None:
        """Move the positions, in place, by their weighted bones into the rest pose."""
        weights[bones >= len(binds)] = 0
        # A bind takes skin space to bone space; the rest pose takes it on to the world. A bone the
        # body does not have (a cloth or physics bone) stays where the mesh's own bind puts it.
        turns = np.tile(np.eye(3, dtype=np.float32), (max(len(binds), 256), 1, 1))
        moves = np.zeros((len(turns), 3), np.float32)
        for i, (bone, (turn, move)) in enumerate(zip(names, binds)):
            if bone in rest:
                world_turn, world_move = rest[bone]
                turns[i], moves[i] = world_turn @ turn, world_turn @ move + world_move
        total = weights.sum(axis=1)
        held = total > 0
        turn = np.einsum("ns,nsij->nij", weights, turns[bones])
        moved = np.einsum("nij,nj->ni", turn, positions) + np.einsum("ns,nsi->ni", weights, moves[bones])
        positions[held] = moved[held] / total[held, None]

    def _old_shape(self, block: int, skin: int):
        """Positions, triangles, and up to four weights and bones per vertex of a NiTriShape."""
        at = self._object(block)[2]
        d = self.blocks[struct.unpack_from("<i", self.blocks[block], at)[0]]
        count, = struct.unpack_from("<H", d, 4)
        if not d[8]:
            raise NifError("damaged mesh, a shape without vertices")
        positions = np.frombuffer(d, "<f4", 3 * count, 9).reshape(count, 3).copy()
        at = 9 + 12 * count
        flags, = struct.unpack_from("<H", d, at)
        at += 6  # vector flags, material
        has_normals = d[at]
        at += 1 + (12 * count * (3 if flags & 0x1000 else 1) if has_normals else 0)
        at += 16  # bounds
        at += 1 + (16 * count if d[at] else 0)
        at += 8 * count * (flags & 1) + 6
        faces, = struct.unpack_from("<H", d, at)
        triangles = np.frombuffer(d, "<u2", 3 * faces, at + 7).reshape(-1, 3) if d[at + 6] else np.zeros((0, 3), "<u2")
        triangles = triangles[(triangles < count).all(axis=1)].astype(np.int64)

        s = self.blocks[struct.unpack_from("<i", self.blocks[skin])[0]]
        total, weighted = struct.unpack_from("<IB", s, 52)
        weights, bones = np.zeros((count, 4), np.float32), np.zeros((count, 4), np.int64)
        used = np.zeros(count, np.int64)
        at = 57
        entry = np.dtype([("vertex", "<u2"), ("weight", "<f4")])
        for bone in range(total if weighted else 0):
            n, = struct.unpack_from("<H", s, at + 68)
            held = np.frombuffer(s, entry, n, at + 70)
            held = held[(held["vertex"] < count) & (held["weight"] > 0)]
            held = held[used[held["vertex"]] < 4]
            vertex = held["vertex"].astype(np.int64)
            weights[vertex, used[vertex]], bones[vertex, used[vertex]] = held["weight"], bone
            used[vertex] += 1
            at += 70 + 6 * n
        return positions, triangles, weights, bones
