"""What the game would see: the winning copy of every file slsbPatcher reads.

Inputs are layers, lowest priority first. A layer is a folder laid out like Skyrim's
Data folder. Three kinds of input become layers:

* an MO2 profile (or instance) folder: its enabled mods in priority order, the game's
  own Data folder below them and the overwrite folder above;
* a folder laid out like Data (it has SLAnims, SKSE or meshes in it);
* any other folder: every folder below it that holds SLAnims or SKSE becomes its own
  layer, the way slsb-convert.py treats its SLAL_Packs folder.

Only loose files are seen; animation packs packed into a BSA are not.

Started from MO2, the program runs inside MO2's virtual file system, where the game's
Data folder shows every enabled mod merged, slsbPatcher's own output included. The mods
are read from their own folders either way; the game's Data folder only adds what no
mod has, and never what an output holds.
"""
from __future__ import annotations

import configparser
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from . import i18n

_lazy = i18n.lazy  # an error's words stay English in the log; the window shows them translated

OUTPUT_MARKER = ("slsbPatcher", "manifest.json")  # inside our own output; that layer is skipped


@dataclass(eq=False)
class Layer:
    name: str
    root: Path
    keys: set[str] = field(default_factory=set)  # lower-case Data-relative paths this layer has
    game: bool = False  # the game's own Data folder (under MO2's VFS: every mod merged)


@dataclass
class Winner:
    layer: Layer
    path: Path
    rel: str  # Data-relative, forward slashes, original case


@dataclass
class GameData:
    layers: list[Layer] = field(default_factory=list)
    skipped_outputs: list[Layer] = field(default_factory=list)
    _files: dict[str, Winner] = field(default_factory=dict)

    def add(self, layer: Layer) -> None:
        # Under MO2's VFS the game's Data folder shows an enabled output's marker too.
        if not layer.game and _child(layer.root, *OUTPUT_MARKER):
            self.skipped_outputs.append(layer)
            return
        self.layers.append(layer)
        # The merged Data under the VFS holds every mod's meshes: far too many to walk, and
        # the packs' FNIS lists come from their own mods anyway.
        walk_meshes = not (layer.game and under_mo2_vfs())
        for path in _interesting_files(layer.root, walk_meshes):
            rel = path.relative_to(layer.root).as_posix()
            layer.keys.add(rel.lower())
            self._files[rel.lower()] = Winner(layer, path, rel)

    def forget_outputs(self) -> None:
        """Drop what the game's Data folder only shows because an output mod is enabled (VFS)."""
        for output in self.skipped_outputs:
            for path in _interesting_files(output.root, False):
                key = path.relative_to(output.root).as_posix().lower()
                winner = self._files.get(key)
                if winner and winner.layer.game:
                    del self._files[key]
                    winner.layer.keys.discard(key)

    def files(self, prefix: str, suffix: str = "", layer: Layer | None = None) -> list[Winner]:
        """Winning files under `prefix`; with `layer`, only paths that layer also has."""
        prefix, suffix = prefix.lower(), suffix.lower()
        keys = layer.keys if layer else self._files.keys()
        return sorted((self._files[key] for key in keys if key.startswith(prefix) and key.endswith(suffix)),
                      key=lambda w: w.rel.lower())


def _child(folder: Path, *names: str) -> Path | None:
    """`folder/names...` with every part matched case-insensitively, or None."""
    current = folder
    for name in names:
        try:
            entries = os.scandir(current)
        except OSError:
            return None
        with entries:
            match = next((Path(e.path) for e in entries if e.name.lower() == name.lower()), None)
        if match is None:
            return None
        current = match
    return current


def _walk(folder: Path):
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames.sort()
        for name in sorted(filenames):
            yield Path(dirpath, name)


def _listing(folder: Path) -> list[Path]:
    """The folder's entries, or nothing when it cannot be read (a permission problem is not a crash)."""
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _interesting_files(root: Path, walk_meshes: bool = True):
    for path in _listing(root):  # plugins, to tell which animation mods are installed
        if path.suffix.lower() in (".esm", ".esp", ".esl") and path.is_file():
            yield path
    slanims = _child(root, "SLAnims")
    if slanims:
        for sub, suffix in (("json", ".json"), ("source", ".txt")):
            folder = _child(slanims, sub)
            if folder:
                for path in _listing(folder):
                    if path.is_file() and path.suffix.lower() == suffix:
                        yield path
        # FNIS lists of a SLAL pack, meshes/actors/<race>/animations/<pack>/FNIS_*_List.txt.
        # Only packs carry them, so other mods' (large) meshes folders are not walked.
        actors = _child(root, "meshes", "actors") if walk_meshes else None
        if actors:
            for path in _walk(actors):
                name = path.name.lower()
                if name.startswith("fnis_") and name.endswith("_list.txt") and path.parent.parent.name.lower() == "animations":
                    yield path
    registry = _child(root, "SKSE", "SexLab", "Registry")
    if registry:
        for path in _walk(registry):
            name = path.name.lower()
            if name.endswith(".slr") or name.endswith(".slsb.json"):
                yield path
    slate = _child(root, "SKSE", "Plugins", "SLATE")
    if slate:
        for path in _listing(slate):
            if path.is_file() and path.suffix.lower() == ".json":
                yield path


def looks_like_data(folder: Path) -> bool:
    return any(_child(folder, name) for name in ("SLAnims", "SKSE", "meshes"))


# ---------------------------------------------------------------------------------- MO2

def _vfs_library() -> Path | None:
    """MO2's virtual file system library, which MO2 loads into every program it starts."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetModuleHandleW.restype = ctypes.c_void_p
        for name in ("usvfs_x64.dll", "usvfs_x86.dll"):
            handle = kernel.GetModuleHandleW(name)
            if handle:
                buffer = ctypes.create_unicode_buffer(32768)
                kernel.GetModuleFileNameW(ctypes.c_void_p(handle), buffer, len(buffer))
                return Path(buffer.value or name)
    except (AttributeError, OSError):
        pass
    return None


def under_mo2_vfs() -> bool:
    """True when MO2 started this program, so its file access goes through MO2's VFS."""
    return _vfs_library() is not None


# MO2's ini files are Qt's: what is not plain ASCII is escaped, in values and in keys.
_VALUE_ESCAPE = re.compile(r"""\\(?:x([0-9a-fA-F]+)|([0-7]{1,3})|(.))|\"""")
_KEY_ESCAPE = re.compile(r"%(?:U([0-9a-fA-F]{4})|([0-9a-fA-F]{2}))")
_CONTROL = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}


def _joined(text: str) -> str:
    """Escapes stand for UTF-16 units: join the pairs that make one character."""
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _ini_value(raw: str) -> str:
    def character(match: re.Match) -> str:
        code, octal, letter = match.groups()
        if code or octal:
            return chr((int(code, 16) if code else int(octal, 8)) & 0xFFFF)
        return _CONTROL.get(letter, letter) if letter else ""  # a bare quote only marks a string
    value = _joined(_VALUE_ESCAPE.sub(character, raw.strip()))
    if value.startswith("@ByteArray(") and value.endswith(")"):  # UTF-8, one character per byte
        value = value[len("@ByteArray("):-1]
        try:
            value = value.encode("latin-1").decode("utf-8")
        except UnicodeError:
            pass
    return value


def _ini_key(raw: str) -> str:
    return _joined(_KEY_ESCAPE.sub(lambda match: chr(int(match[1] or match[2], 16)), raw))


def _read_mo2_ini(instance: Path) -> dict[str, dict[str, str]]:
    ini = _child(instance, "ModOrganizer.ini")
    if not ini:
        return {}
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    try:
        parser.read(ini, encoding="utf-8-sig")
    except (configparser.Error, UnicodeDecodeError):
        return {}
    return {section: {k: _ini_value(v) for k, v in parser.items(section)} for section in parser.sections()}


def _mo2_dir(settings: dict[str, str], key: str, base: Path, default: str) -> Path:
    value = settings.get(key, "")
    if not value:
        return base / default
    value = value.replace("%BASE_DIR%", str(base))
    path = Path(value)
    return path if path.is_absolute() else base / path


@dataclass
class Mo2Instance:
    folder: Path        # where ModOrganizer.ini is
    mods: Path
    overwrite: Path
    profiles: Path
    game: Path | None   # the game folder MO2 runs (a Stock Game / Game Root included)
    ini: dict

    @staticmethod
    def read(folder: Path) -> Mo2Instance | None:
        ini = _read_mo2_ini(folder)
        if not ini:
            return None
        settings = ini.get("Settings", {})
        base = _mo2_dir(settings, "base_directory", folder, ".")
        game = ini.get("General", {}).get("gamePath", "")
        return Mo2Instance(folder, _mo2_dir(settings, "mod_directory", base, "mods"),
                           _mo2_dir(settings, "overwrite_directory", base, "overwrite"),
                           _mo2_dir(settings, "profiles_directory", base, "profiles"),
                           Path(game) if game else None, ini)

    def selected_profile(self) -> str:
        """The profile MO2 has selected now (MO2 saves it when you switch)."""
        fresh = _read_mo2_ini(self.folder) or self.ini
        return fresh.get("General", {}).get("selected_profile", "Default")


def _mo2_folders(near: list[Path]) -> list[Path]:
    """Where a ModOrganizer.ini may be: `near`, the MO2 that started this program (a portable
    instance keeps it beside ModOrganizer.exe, as its VFS library), and the global instances."""
    library, local = _vfs_library(), os.environ.get("LOCALAPPDATA")
    folders = near + (list(library.parents)[:2] if library else [])
    if local and Path(local, "ModOrganizer").is_dir():
        folders += sorted(p for p in Path(local, "ModOrganizer").iterdir() if p.is_dir())
    return list(dict.fromkeys(folders))


def mo2_instance_of(path: Path) -> Mo2Instance | None:
    """The MO2 instance whose mods folder holds `path`, when slsbPatcher is installed as a mod."""
    path = path.resolve()
    for folder in _mo2_folders(list(path.parents)[:6]):
        instance = Mo2Instance.read(folder)
        if instance is None:
            continue
        try:
            path.relative_to(instance.mods.resolve())
        except (ValueError, OSError):
            continue
        return instance
    return None


def is_mo2_instance(folder: Path) -> bool:
    return _child(folder, "ModOrganizer.ini") is not None


def is_game_data(folder: Path) -> bool:
    """The game's Data folder (as MO2's VFS shows it, or the real one): never replaced whole."""
    return _child(folder, "Skyrim.esm") is not None


def mo2_output_folder(instance: Mo2Instance, exe: Path) -> Path:
    """Where MO2 puts the files of the executable entry that runs `exe` (its real path).

    The mod its "Create files in mod instead of overwrite" names (the profile's
    [custom_overwrites], keyed by the entry's title), else overwrite. A program MO2 runs must
    write there itself, by real path: writing a file that some mod already has through the
    game's Data folder changes that mod's own copy in place.
    """
    target = str(exe.resolve()).replace("\\", "/").lower()
    executables = instance.ini.get("customExecutables", {})
    titles = [executables.get(key[:-len("binary")] + "title", "") for key, value in executables.items()
              if key.endswith("\\binary") and value.replace("\\", "/").lower() == target]
    profile = _child(instance.profiles, instance.selected_profile())
    settings = _child(profile, "settings.ini") if profile else None
    if titles and settings:
        parser = configparser.RawConfigParser(strict=False, interpolation=None)
        parser.optionxform = str
        try:
            parser.read(settings, encoding="utf-8-sig")
            overwrites = {_ini_key(k): _ini_value(v) for k, v in parser.items("custom_overwrites")}
        except (configparser.Error, UnicodeDecodeError):
            overwrites = {}
        mod = next((overwrites[t] for t in titles if overwrites.get(t)), "")
        if mod:
            return _child(instance.mods, mod) or instance.mods / mod
    return instance.overwrite


def instances_of_data(path: Path, cwd: Path | None = None) -> Iterator[tuple[Mo2Instance, Path]]:
    """The MO2 instances whose game Data folder holds `path`, and `path` relative to that folder.

    Looks above `path`, above and at the working folder, and wherever MO2 may keep an instance.
    """
    path = path.resolve()
    near = ([cwd.resolve()] + list(cwd.resolve().parents)[:6] if cwd else []) + list(path.parents)[:6]
    for folder in _mo2_folders(near):
        instance = Mo2Instance.read(folder)
        data = _child(instance.game, "Data") if instance and instance.game else None
        if data is None:
            continue
        try:
            yield instance, path.relative_to(data.resolve())
        except ValueError:
            continue


def real_path(virtual: Path, cwd: Path | None = None) -> Path | None:
    """The real file behind a path in an MO2 instance's virtual game Data folder: the copy in
    the highest priority enabled mod (or overwrite) that has it, or None.

    Several instances may share one game folder: the one whose copy is the file seen there wins.
    """
    first = None
    for instance, rel in instances_of_data(virtual, cwd):
        for layer in reversed(mo2_layers(instance.folder) or []):  # highest priority first
            path = None if layer.game else _child(layer.root, *rel.parts)
            if path:
                try:
                    if os.path.samefile(virtual, path):
                        return path
                except OSError:
                    pass
                first = first or path
                break
    return first


def real_mod_folder(virtual_exe: Path, cwd: Path | None = None) -> Path | None:
    """Where a program MO2 started from a mod really is, given where it sees itself.

    MO2 runs an exe that lives in a mod from the exe's place in the virtual game Data folder,
    so the program finds itself in `<game>/Data`, and files it writes beside itself land in
    MO2's overwrite. This is the folder of the mod that holds the exe.
    """
    path = real_path(virtual_exe, cwd)
    return path.parent if path else None


def mo2_profile(folder: Path) -> tuple[Mo2Instance, Path] | None:
    """The MO2 instance and the profile folder an input stands for, or None when it is neither."""
    profile = folder if _child(folder, "modlist.txt") else None
    instance = Mo2Instance.read(folder.parent.parent if profile else folder)
    if instance is None:
        if profile is None:
            return None
        root = folder.parent.parent
        instance = Mo2Instance(root, root / "mods", root / "overwrite", folder.parent, None, {})
    if profile is None:
        profile = _child(instance.profiles, instance.selected_profile())
        if not profile or not _child(profile, "modlist.txt"):
            return None
    return instance, profile


def mo2_layers(folder: Path) -> list[Layer] | None:
    """The layers of an MO2 profile or instance folder, lowest priority first, or None."""
    found = mo2_profile(folder)
    if not found:
        return None
    instance, profile = found

    enabled = []
    for line in _child(profile, "modlist.txt").read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if line.startswith("+") and not line.endswith("_separator"):
            enabled.append(line[1:])

    layers = []
    data = _child(instance.game, "Data") if instance.game else None
    if data:
        layers.append(Layer("(game Data)", data, game=True))
    for name in reversed(enabled):  # modlist.txt lists the highest priority first
        root = instance.mods / name
        if root.is_dir():
            layers.append(Layer(name, root))
    if instance.overwrite.is_dir():
        layers.append(Layer("(overwrite)", instance.overwrite))
    return layers


def layers_for_input(folder: Path) -> list[Layer]:
    folder = folder.resolve()
    if not folder.is_dir():
        raise FileNotFoundError(_lazy("not a folder: %(path)s", path=folder))
    mo2 = mo2_layers(folder)
    if mo2 is not None:
        return mo2
    if looks_like_data(folder):
        return [Layer(folder.name, folder)]
    layers = []
    for dirpath, dirnames, _files in os.walk(folder):
        dirnames.sort()
        here = Path(dirpath)
        if here != folder and (_child(here, "SLAnims") or _child(here, "SKSE")):
            dirnames.clear()  # a pack's own subfolders are part of it
            parts = here.relative_to(folder).parts
            if not any(part.startswith("!") for part in parts):  # slsb-convert.py's way to park a pack
                layers.append(Layer("/".join(parts), here))
        elif len(here.relative_to(folder).parts) >= 4:
            dirnames.clear()
    return layers


def load(inputs: list[Path]) -> GameData:
    data = GameData()
    for folder in inputs:
        for layer in layers_for_input(folder):
            data.add(layer)
    data.forget_outputs()
    return data
