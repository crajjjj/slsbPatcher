"""Reads files out of Skyrim BSA archives (version 104 of Legendary Edition, 105 of Special Edition)."""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

COMPRESSED, EMBEDDED_NAMES = 0x4, 0x100


class Archive:
    def __init__(self, path: Path, prefix: str = ""):
        """`prefix` (lower case, forward slashes) keeps only the files below that folder."""
        self.path = path
        self.files: dict[str, tuple[int, int]] = {}  # lower-case path -> (size, offset)
        with open(path, "rb") as f:
            head = f.read(36)
            if head[:4] != b"BSA\0":
                raise ValueError("not a BSA archive")
            self.version, _, flags, folders, count, _, names_size = struct.unpack_from("<7I", head, 4)
            if self.version not in (104, 105):
                raise ValueError(f"BSA version {self.version} is not supported")
            self.compressed, self.embedded = bool(flags & COMPRESSED), bool(flags & EMBEDDED_NAMES)
            entry = "<QIIQ" if self.version == 105 else "<QII"
            size = struct.calcsize(entry)
            table = f.read(folders * size)
            counts = [struct.unpack_from(entry, table, i * size)[1] for i in range(folders)]
            records = []
            for n in counts:
                name = f.read(f.read(1)[0])[:-1].decode("cp1252", "replace").lower().replace("\\", "/")
                block = f.read(16 * n)
                records.append((name, block))
            names = f.read(names_size).split(b"\0")
        at = 0
        for (folder, block), n in zip(records, counts):
            if folder.startswith(prefix):
                for i in range(n):
                    size, offset = struct.unpack_from("<II", block, 16 * i + 8)
                    self.files[f"{folder}/{names[at + i].decode('cp1252', 'replace').lower()}"] = size, offset
            at += n

    def read(self, rel: str) -> bytes:
        size, offset = self.files[rel]
        compressed = self.compressed ^ bool(size & 0x40000000)
        size &= 0x3FFFFFFF
        with open(self.path, "rb") as f:
            f.seek(offset)
            raw = f.read(size)
        if self.embedded:
            raw = raw[1 + raw[0]:]
        if not compressed:
            return raw
        if self.version == 104:
            return zlib.decompress(raw[4:])
        import lz4.frame
        return lz4.frame.decompress(raw[4:])
