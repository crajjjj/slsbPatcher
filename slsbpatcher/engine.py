"""What slsbPatcher does, shared by the command line and the window.

For every SLAL animation json in the load order:
  * a registry (.slr) that already converts it is PATCHED with the action logs, keeping
    its author's scenes, stage graph, ids and offsets, and only touching tags. Scenes still
    copied 1:1 from the SLAL json by an older converter also get the legacy SexLab
    placement (`placement`), which the SLAL offsets were authored for;
  * a json that no registry covers yet is CONVERTED by Scene Builder's own SLAL import
    (registry, FNIS lists and behavior files), with the action logs.
Everything is written to one output folder, to install as a mod with the highest priority.

`scan()` reads the load order once; `execute()` decides and writes from a scan and options.
"""
from __future__ import annotations

import json
import logging
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import __version__, actionlog, convert, gamedata, i18n, install, patcher, placement, scenebuilder, slr

_lazy = i18n.lazy  # a refusal's words stay English in the log; the window shows them translated

log = logging.getLogger("slsbpatcher")
MAX_NAMES = 40


@dataclass
class Options:
    inputs: list[Path]
    out: Path
    logs: list[Path] = field(default_factory=list)       # extra log files or folders
    installed_logs: bool = True
    skip_logs: list[str] = field(default_factory=list)   # installed log file names to leave out
    official_tags: bool = False
    patch: bool = True
    placement: bool = True  # when patching, place scenes still copied 1:1 from their SLAL json
    convert: bool = True
    reconvert: list[str] = field(default_factory=list)   # json name or stem, or mod name
    update: list[Path] = field(default_factory=list)     # folders of earlier *.slsb.json
    author: str | None = None
    scene_builder: str | None = None
    zip: bool = False
    dry_run: bool = False
    skip_packs: list[str] = field(default_factory=list)       # SLAL json names (or stems) to leave alone
    skip_registries: list[str] = field(default_factory=list)  # registry paths or file names to leave alone
    skip_animations: list[str] = field(default_factory=list)  # animation names (or * patterns) left out of conversions


@dataclass
class Registry:
    winner: gamedata.Winner
    data: bytes
    parsed: slr.SlrFile
    project: gamedata.Winner | None = None
    project_data: dict | None = None


@dataclass
class SlalJson:
    winner: gamedata.Winner
    animations: list[tuple[str, set[str]]]  # (name, events lower case)
    positions: dict[str, placement.SlalPosition] = field(default_factory=dict)  # by event, lower case
    covered_by: dict[int, int] = field(default_factory=dict)  # registry index -> animations of this json it holds
    covered: int = 0

    def main_registry(self) -> int | None:
        """The registry holding most of this json's animations (others share a few events)."""
        return max(self.covered_by, key=lambda index: self.covered_by[index]) if self.covered_by else None

    def matches(self, names: list[str]) -> bool:
        keys = {self.winner.path.name.lower(), self.winner.path.stem.lower(), self.winner.layer.name.lower()}
        return any(name.lower() in keys for name in names)


@dataclass
class Scan:
    inputs: list[Path]
    data: gamedata.GameData
    installed_logs: list[actionlog.LogFile]
    extra_logs: list[actionlog.LogFile]
    registries: list[Registry]
    slal: list[SlalJson]
    problems: list[str]
    seconds: float = 0.0

    def registry_sources(self) -> dict[int, list[int]]:
        """For each registry (by index), the SLAL jsons (by index) it is the main registry of."""
        sources: dict[int, list[int]] = {}
        for index, item in enumerate(self.slal):
            main = item.main_registry()
            if main is not None:
                sources.setdefault(main, []).append(index)
        return sources


@dataclass
class PatchedRegistry:
    rel: str
    mod: str
    changes: list[patcher.TagChange]
    project_rel: str = ""
    placed: list[placement.PlacedScene] = field(default_factory=list)

    @property
    def added(self) -> int:
        return sum(change.added for change in self.changes)

    @property
    def removed(self) -> int:
        return sum(not change.added for change in self.changes)

    @property
    def scenes(self) -> set[str]:
        """Scenes whose tags changed."""
        return {change.scene for change in self.changes}


@dataclass
class Partial:
    json_name: str
    mod: str
    covered: int
    total: int
    missing: list[str]


@dataclass
class Outcome:
    options: Options
    logs: list[actionlog.LogFile] = field(default_factory=list)
    registries: int = 0
    patched: list[PatchedRegistry] = field(default_factory=list)
    up_to_date: int = 0
    produced: list[convert.Produced] = field(default_factory=list)
    would_convert: list[tuple[str, str]] = field(default_factory=list)  # (json, mod) in a preview
    partial: list[Partial] = field(default_factory=list)
    left_alone_packs: list[str] = field(default_factory=list)       # unticked SLAL jsons
    left_alone_registries: list[str] = field(default_factory=list)  # unticked registries (rel paths)
    # (json, registry rel path, scenes): a re-conversion drops these scenes of the registry it replaces,
    # since the installed SLAL json does not have them (an older pack winning, or scenes made by hand)
    reconvert_drops: list[tuple[str, str, list[str]]] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    zaz_unconverted: str = ""  # the mod holding ZaZ Animation Pack when no registry plays its animations
    skipped_official: int = 0
    problems: list[str] = field(default_factory=list)
    written: int = 0
    written_files: list[str] = field(default_factory=list)  # Data-relative paths this run wrote
    out: Path | None = None
    summary: list[str] = field(default_factory=list)
    report: list[str] = field(default_factory=list)

    @property
    def converted(self) -> bool:
        return bool(self.produced)

    @property
    def code(self) -> int:
        return 1 if self.problems else 0


def read_extra_logs(paths: list[Path]) -> tuple[list[actionlog.LogFile], list[str]]:
    files, problems = [], []
    for path in paths:
        try:
            items = sorted(p for p in path.iterdir() if p.suffix.lower() == ".json") if path.is_dir() else [path]
        except OSError as error:
            problems.append(f"{path}: {error}")
            continue
        for item in items:
            try:
                log_file = actionlog.read_log_file(item)
            except OSError as error:
                problems.append(f"{item}: {error}")
                continue
            if log_file:
                files.append(log_file)
            elif path.is_file():
                problems.append(f"{item} has no slate.actionlog list")
    return files, problems


def _load_registries(data: gamedata.GameData, problems: list[str]) -> list[Registry]:
    registries = []
    for winner in data.files("skse/sexlab/registry/", ".slr"):
        try:
            raw = winner.path.read_bytes()
            registries.append(Registry(winner, raw, slr.parse_slr(raw)))
        except (OSError, slr.SlrError) as error:
            problems.append(f"{winner.rel} ({winner.layer.name}): unreadable, {error}")
    projects = []
    for winner in data.files("skse/sexlab/registry/", ".slsb.json"):
        try:
            projects.append((winner, json.loads(winner.path.read_text(encoding="utf-8-sig"))))
        except (OSError, ValueError, UnicodeDecodeError) as error:
            problems.append(f"{winner.rel} ({winner.layer.name}): unreadable project, {error}")
    # A registry's project is the one whose scene ids it holds: file names differ
    # (FunnyBiznessBound.slsb.json builds FunnyBizBound.slr).
    for registry in registries:
        ids = {scene.id for scene in registry.parsed.scenes}
        for winner, project in projects:
            if ids and ids == patcher.project_scene_ids(project) and project.get("prefix_hash") == registry.parsed.prefix_hash:
                registry.project, registry.project_data = winner, project
                break
    return registries


def _hkx_stems(data: gamedata.GameData, layer: gamedata.Layer) -> dict[str, str]:
    """SLAL event -> the .hkx stem it plays, both lower case, from the pack's own FNIS lists.

    Scene Builder 3.1.2 names each converted event after its .hkx, so a registry it made
    holds these stems where older conversions hold the SLAL events.
    """
    stems: dict[str, str] = {}
    for winner in data.files("meshes/actors/", "_list.txt", layer):
        try:
            text = convert._read_text(winner.path)
        except OSError:
            continue
        for line in text.splitlines():
            parts = line.split()
            hkx = next((i for i, part in enumerate(parts) if part.lower().endswith(".hkx")), 0)
            if hkx >= 2 and not parts[hkx - 1].startswith("-"):
                stem = parts[hkx].replace("\\", "/").rsplit("/", 1)[-1][:-len(".hkx")]
                stems.setdefault(parts[hkx - 1].lower(), stem.lower())
    return stems


def _load_slal(data: gamedata.GameData, registries: list[Registry], problems: list[str]) -> list[SlalJson]:
    event_owner: dict[str, set[int]] = {}
    for index, registry in enumerate(registries):
        for event in registry.parsed.events():
            event_owner.setdefault(event, set()).add(index)
    stems_by_layer: dict[gamedata.Layer, dict[str, str]] = {}
    jsons = []
    for winner in data.files("slanims/json/", ".json"):
        try:
            raw = json.loads(convert._read_text(winner.path))
            animations = []
            for animation in raw.get("animations", []):
                events = {str(stage.get("id", "")).lower() for actor in animation.get("actors", [])
                          for stage in actor.get("stages", [])} - {""}
                animations.append((animation.get("name", ""), events))
        except (OSError, ValueError, AttributeError, TypeError) as error:
            problems.append(f"{winner.rel} ({winner.layer.name}): unreadable SLAL json, {error}")
            continue
        if winner.layer not in stems_by_layer:
            stems_by_layer[winner.layer] = _hkx_stems(data, winner.layer)
        stems = stems_by_layer[winner.layer]
        by_stem = [{stems[e] for e in events if e in stems} - events for _, events in animations]
        # Bare .hkx stems repeat across packs far more than SLAL events do, so a registry
        # covers this json by them only when it holds at least half of its animations.
        hits: dict[int, int] = {}
        for (_, events), found in zip(animations, by_stem):
            for owner in set().union(*(event_owner.get(e, set()) for e in events | found)):
                hits[owner] = hits.get(owner, 0) + 1
        trusted = {owner for owner, count in hits.items() if 2 * count >= len(animations)}
        for n, ((name, events), found) in enumerate(zip(animations, by_stem)):
            matched = {s for s in found if event_owner.get(s, set()) & trusted}
            if matched:
                animations[n] = (name, events | matched)
        item = SlalJson(winner, animations, placement.slal_positions(raw))
        for (_, events), found in zip(animations, by_stem):
            owners = set().union(*(event_owner.get(e, set()) for e in events - found)) if events else set()
            owners |= {owner for s in events & found for owner in event_owner.get(s, set()) if owner in trusted}
            if owners:
                item.covered += 1
                for owner in owners:
                    item.covered_by[owner] = item.covered_by.get(owner, 0) + 1
        jsons.append(item)
    return jsons


def scan(inputs: list[Path], extra_logs: list[Path]) -> Scan:
    started = time.time()
    problems: list[str] = []
    data = gamedata.load(inputs)
    installed = []
    for winner in data.files("skse/plugins/slate/", ".json"):
        try:
            log_file = actionlog.read_log_file(winner.path, f"{winner.path.name} ({winner.layer.name})")
        except OSError as error:
            problems.append(f"{winner.rel} ({winner.layer.name}): unreadable, {error}")
            continue
        if log_file:
            log_file.layer = winner.layer.name
            installed.append(log_file)
    extra, extra_problems = read_extra_logs(extra_logs)
    problems += extra_problems
    registries = _load_registries(data, problems)
    slal = _load_slal(data, registries, problems)
    return Scan(list(inputs), data, installed, extra, registries, slal, problems, time.time() - started)


ZAZ_PLUGIN = "zazanimationpack.esm"


def zaz_unconverted(data: gamedata.GameData, events: set[str]) -> str:
    """The mod holding ZaZ Animation Pack when no registry plays its animations, else "".

    ZaZ is no SLAL pack: it registers its scenes with its own script, which P+ does not run, so
    nothing converts it. Its animations are named Zap* and ZazAP*; packs that only borrow the name
    (BakaFactory's Babo_Zaz*, Devious Devices' DDC_*) do not count.
    """
    plugin = data.files(ZAZ_PLUGIN)
    if not plugin or any(event.lower().startswith(("zap", "zazap")) for event in events):
        return ""
    return plugin[0].layer.name


def is_skipped(log_file: actionlog.LogFile, skip_logs: list[str]) -> bool:
    skip = {name.lower() for name in skip_logs}
    return log_file.path.name.lower() in skip or log_file.path.stem.lower() in skip


def selected_logs(found: Scan, options: Options) -> actionlog.ActionLogs:
    files = [f for f in found.installed_logs if options.installed_logs and not is_skipped(f, options.skip_logs)]
    files += [f for f in found.extra_logs if not is_skipped(f, options.skip_logs)]
    return actionlog.build_logs(files, options.official_tags)


def _in_game_data(out: Path) -> bool:
    return any(gamedata.is_game_data(folder) for folder in (out, *out.parents))


def mo2_place(out: Path) -> str:
    """"overwrite" for MO2's overwrite folder, "mod" for the folder of an MO2 mod, else "".

    MO2's settings can put both anywhere, away from ModOrganizer.ini and under another name, so
    the instance slsbPatcher is installed in says where they are. Any other instance is known
    only by its ModOrganizer.ini beside them.
    """
    out, instance = out.resolve(), install.mo2()
    if instance and out == instance.overwrite.resolve():
        return "overwrite"
    if instance and out.parent == instance.mods.resolve():
        return "mod"
    if out.name.lower() == "overwrite" and gamedata.is_mo2_instance(out.parent):
        return "overwrite"
    return "mod" if gamedata.is_mo2_instance(out.parent.parent) else ""


def out_is_usable(out: Path) -> bool:
    """Whether slsbPatcher may write its output into this folder.

    Yes when it is missing, empty (an MO2 mod holding only its meta.ini counts), an earlier
    slsbPatcher output, MO2's overwrite, or the game's Data folder when MO2 is not running this
    program. Never the game's Data folder under MO2: writing a file there that a mod already has
    changes that mod's own copy.
    """
    if gamedata.under_mo2_vfs() and _in_game_data(out):
        return False
    if not out.exists() or (out / gamedata.OUTPUT_MARKER[0] / gamedata.OUTPUT_MARKER[1]).is_file():
        return True
    if all(entry.name.lower() == "meta.ini" for entry in out.iterdir()):
        return True
    return gamedata.is_game_data(out) or mo2_place(out) == "overwrite"


def out_refusal(out: Path) -> str | None:
    """Why slsbPatcher will not write into this folder, or None when it may."""
    if out_is_usable(out):
        return None
    if gamedata.under_mo2_vfs() and _in_game_data(out):
        return _lazy("%(out)s is in the game's Data folder: under MO2, writing there changes other mods' files. "
                     "Pick a mod folder, or leave the output folder unset so it follows MO2", out=out)
    if mo2_place(out) == "mod":
        return _lazy("%(out)s is not empty and is not an slsbPatcher output; pick another output folder, or an "
                     "empty mod in MO2 (Executables, slsbPatcher, \"Create files in mod instead of overwrite\")",
                     out=out)
    return _lazy("%(out)s is not empty and is not an slsbPatcher output; pick another output folder", out=out)


def _plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


SECTIONS = ("files", "armor_files")  # what each page wrote, in the manifest: scenes, armor keywords
REPORTS = ("report.txt", "armor-report.txt")


def read_manifest(out: Path) -> dict:
    marker = out / gamedata.OUTPUT_MARKER[0] / gamedata.OUTPUT_MARKER[1]
    try:
        manifest = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return manifest if isinstance(manifest, dict) else {}


def _remove_stale(out: Path, previous: set[str], files: set[str]) -> None:
    """Delete what the previous run wrote into `out` and this one does not.

    Nothing else in the folder is touched: an MO2 mod's meta.ini, or other programs' files in
    overwrite or in the game's Data folder, stay.
    """
    for rel in sorted(previous - files):
        path = out.joinpath(*rel.split("/"))
        if path.is_file():
            path.unlink()
            for folder in path.parents:  # folders the removal left empty
                if folder == out or any(folder.iterdir()):
                    break
                folder.rmdir()


def write_files(out: Path, inputs: list[Path], files: dict[str, bytes], section: str = SECTIONS[0]) -> Path:
    """Write one page's files into the output folder and its manifest.

    The pages share the folder: each replaces only what it wrote itself before.
    """
    out = out.resolve()
    refusal = out_refusal(out)
    if refusal:
        raise RuntimeError(refusal)
    out.mkdir(parents=True, exist_ok=True)
    manifest = read_manifest(out)
    _remove_stale(out, set(manifest.get(section, [])), set(files))
    for rel, content in sorted(files.items()):
        target = out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    manifest = {"tool": "slsbPatcher", "version": __version__, "created": datetime.now().isoformat(timespec="seconds"),
                "inputs": [str(p) for p in inputs]} | {name: manifest.get(name, []) for name in SECTIONS}
    manifest[section] = sorted(files)
    marker = out / gamedata.OUTPUT_MARKER[0]
    marker.mkdir(exist_ok=True)
    (marker / gamedata.OUTPUT_MARKER[1]).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return out


def pack_zip(out: Path) -> Path:
    """Pack what slsbPatcher wrote into the output folder: in the game's Data folder everything
    else is the game."""
    manifest, marker = read_manifest(out), gamedata.OUTPUT_MARKER[0]
    written = sorted({rel for name in SECTIONS for rel in manifest.get(name, [])})
    written += [f"{marker}/{name}" for name in (gamedata.OUTPUT_MARKER[1], *REPORTS)]
    target = zip_path(out)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in written:
            path = out.joinpath(*rel.split("/"))
            if path.is_file():
                zf.write(path, rel)
    return target


def _write_output(options: Options, outcome: Outcome, out_files: dict[str, bytes]) -> None:
    outcome.out = write_files(options.out, options.inputs, out_files)
    outcome.written, outcome.written_files = len(out_files), sorted(out_files)


def execute(options: Options, found: Scan | None = None) -> Outcome:
    started = time.time()
    found = found or scan(options.inputs, options.logs)
    data, registries, slal = found.data, found.registries, found.slal
    outcome = Outcome(options, registries=len(registries), problems=list(found.problems))
    logs = selected_logs(found, options)
    outcome.logs = logs.files
    outcome.skipped_official = sum(f.official_tags for f in logs.files)

    # Decide: patch what a registry covers, convert what nothing covers, leave the unticked alone.
    to_convert: dict[int, convert.Job] = {}
    replaced: dict[int, str] = {}  # registry index -> json it is re-converted from
    all_events = set().union(*(registry.parsed.events() for registry in registries)) if registries else set()
    sources = found.registry_sources()
    skipped_packs = {name.lower() for name in options.skip_packs}
    skipped_registries = {name.lower() for name in options.skip_registries}

    def pack_skipped(item: SlalJson) -> bool:
        return item.winner.path.name.lower() in skipped_packs or item.winner.path.stem.lower() in skipped_packs

    def registry_skipped(index: int) -> bool:
        """Named outright, or the registry of SLAL jsons that are all left alone."""
        registry = registries[index]
        if registry.winner.rel.lower() in skipped_registries or registry.winner.path.name.lower() in skipped_registries:
            return True
        owners = sources.get(index, [])
        return bool(owners) and all(pack_skipped(slal[i]) for i in owners)

    for item in slal:
        if pack_skipped(item):
            outcome.left_alone_packs.append(item.winner.path.name)
            continue
        # Leaving out an animation of a pack that has a registry builds that registry again without it.
        left_out = item.covered and any(convert.left_out(name, options.skip_animations) for name, _ in item.animations)
        reconvert = item.matches(options.reconvert) or (options.convert and left_out)
        if item.covered and not reconvert:
            missing = [name for name, events in item.animations
                       if not events & all_events and not convert.left_out(name, options.skip_animations)]
            if missing:
                outcome.partial.append(Partial(item.winner.path.name, item.winner.layer.name, item.covered,
                                               len(item.animations), missing))
            continue
        if not options.convert or not item.animations:
            continue
        if all(convert.left_out(name, options.skip_animations) for name, _ in item.animations):
            outcome.left_alone_packs.append(item.winner.path.name)  # every animation is left out
            continue
        layer_index = next(i for i, layer in enumerate(data.layers) if layer is item.winner.layer)
        job = to_convert.setdefault(layer_index, convert.Job(item.winner.layer, []))
        job.jsons.append(item.winner)
        if reconvert and item.covered_by:
            index = item.main_registry()
            if index in replaced:
                outcome.problems.append(f"re-convert {item.winner.path.name}: {registries[index].winner.rel} is already "
                                        f"replaced by {replaced[index]}; the new registry is written beside it")
            else:
                project = registries[index].project
                job.replace[item.winner.path.stem.lower()] = (registries[index].winner.rel, project.rel if project else "")
                replaced[index] = item.winner.path.name
                in_json = {convert.animation_key(name) for name, _ in item.animations}
                dropped = sorted(scene.name for scene in registries[index].parsed.scenes
                                 if convert.animation_key(scene.name) not in in_json)
                if dropped:
                    outcome.reconvert_drops.append((item.winner.path.name, registries[index].winner.rel, dropped))

    ops = logs.ops_by_scene()
    out_files: dict[str, bytes] = {}
    matched: set[str] = set()

    # ---- patch
    if options.patch:
        for index, registry in enumerate(registries):
            if index in replaced:
                continue
            if registry_skipped(index):
                outcome.left_alone_registries.append(registry.winner.rel)
                continue
            fixed, placed = {}, []
            if options.placement:
                positions: dict[str, placement.SlalPosition] = {}
                for owner in sources.get(index, []):
                    if not pack_skipped(slal[owner]):
                        positions.update(slal[owner].positions)
                fixed, placed = placement.place_registry(registry.data, registry.parsed, positions)
            patched, applied = patcher.patch_slr(registry.data, ops, fixed, registry.parsed)
            matched |= applied.matched
            if patched == registry.data:
                outcome.up_to_date += 1
                continue
            out_files[registry.winner.rel] = patched
            entry = PatchedRegistry(registry.winner.rel, registry.winner.layer.name, applied.changes, placed=placed)
            if registry.project and registry.project_data is not None:
                project = json.loads(json.dumps(registry.project_data))
                tagged = patcher.patch_project(project, ops)
                if placement.place_project(project, placed) or tagged:
                    out_files[registry.project.rel] = patcher.dump_project(project).encode("utf-8")
                    entry.project_rel = registry.project.rel
            outcome.patched.append(entry)

    # ---- convert
    if to_convert and options.dry_run:
        outcome.would_convert = [(w.path.name, job.layer.name) for job in to_convert.values() for w in job.jsons]
    elif to_convert:
        previous: dict[str, dict] = {}
        for registry in registries:
            if registry.project_data:
                previous[registry.project_data.get("pack_name")] = registry.project_data
        for folder in options.update:
            for path in sorted(folder.rglob("*.slsb.json")):
                try:
                    project = json.loads(path.read_text(encoding="utf-8-sig"))
                    previous[project.get("pack_name")] = project
                except (OSError, ValueError, UnicodeDecodeError) as error:
                    outcome.problems.append(f"{path}: not used as an earlier conversion, {error}")
        exe = scenebuilder.find(options.scene_builder)
        work = Path(tempfile.mkdtemp(prefix="slsbpatcher-"))
        try:
            result = convert.run(list(to_convert.values()), data, work, exe, previous, logs.files, options.author,
                                 options.skip_animations)
            taken = {rel.lower() for rel in out_files}
            for rel, path in result.files.items():
                if rel.lower() in taken:
                    outcome.problems.append(f"{rel}: written by both the patch and a conversion; kept the conversion")
                out_files[rel] = path.read_bytes()
        finally:
            shutil.rmtree(work, ignore_errors=True)
        outcome.produced = result.produced
        outcome.problems.extend(result.errors)
        for produced in result.produced:
            matched |= {actionlog.lower(actionlog.trim(name)) for name in produced.scenes}

    known = {actionlog.lower(actionlog.trim(s.name)) for r in registries for s in r.parsed.scenes}
    outcome.unmatched = sorted(name for name in logs.scene_names() - matched if name not in known)
    outcome.zaz_unconverted = zaz_unconverted(data, all_events)

    if not options.dry_run and out_files:
        _write_output(options, outcome, out_files)
    outcome.summary = summarize(outcome, len(data.layers), bool(replaced), found.seconds + time.time() - started)
    outcome.report = outcome.summary + [""] + _details(outcome, data, replaced)
    if outcome.out:
        marker = outcome.out / gamedata.OUTPUT_MARKER[0]
        (marker / REPORTS[0]).write_text("\n".join(outcome.report) + "\n", encoding="utf-8")
        if options.zip:
            pack_zip(outcome.out)
    return outcome


def zip_path(out: Path) -> Path:
    """Beside the output folder; for the game's Data folder, in the slsbPatcher folder of the output."""
    if gamedata.is_game_data(out):
        return out / gamedata.OUTPUT_MARKER[0] / "slsbPatcher Output.zip"
    return out.with_suffix(".zip")


def by_mod(patched: list[PatchedRegistry]) -> list[tuple[str, list[PatchedRegistry]]]:
    """Patched registries grouped by mod, the most changed mod first."""
    groups: dict[str, list[PatchedRegistry]] = {}
    for p in patched:
        groups.setdefault(p.mod, []).append(p)
    return sorted(groups.items(), key=lambda kv: -sum(len(p.changes) for p in kv[1]))


def tag_counts(patched: list[PatchedRegistry]) -> list[tuple[str, int]]:
    """`+tag` / `-tag` with how many scenes got that change, the most common first."""
    counts: dict[str, int] = {}
    for c in (c for p in patched for c in p.changes):
        key = f"{'+' if c.added else '-'}{c.tag}"
        counts[key] = counts.get(key, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def placement_counts(placed: list[placement.PlacedScene]) -> str:
    """`placed` in a few words: how many got centered, furniture, a marker."""
    counts = [(sum(p.stages_centered for p in placed), "stage", "centered"),
              (sum(p.furniture_after is not None for p in placed), "scene", "put on {} furniture"),
              (sum(p.marker is not None for p in placed), "scene", "moved to {} marker")]
    return ", ".join(f"{_plural(n, what)} {done.format('its' if n == 1 else 'their')}" for n, what, done in counts if n)


def summarize(o: Outcome, layers: int, reconverted: bool, seconds: float) -> list[str]:
    """The high-level report: what was patched and converted, by mod, by log and by tag."""
    lines = [f"slsbPatcher {__version__}, {datetime.now():%Y-%m-%d %H:%M}", "", "SUMMARY"]
    log_lines = sum(len(f.lines) for f in o.logs)
    lines.append(f"  Read {_plural(len(o.logs), 'action log')} ({_plural(log_lines, 'line')}) and "
                 f"{_plural(o.registries, 'registry', 'registries')} from {_plural(layers, 'mod')}.")

    if not o.options.patch:
        lines.append("  Patching is off.")
    elif o.patched:
        changes = [c for p in o.patched for c in p.changes]
        added = sum(c.added for c in changes)
        scenes = sum(len(p.scenes) for p in o.patched)
        tagged = sum(bool(p.changes) for p in o.patched)
        if changes:
            lines.append(f"  Patched {tagged} of {_plural(o.registries, 'registry', 'registries')}: "
                         f"{_plural(added, 'tag')} added, {len(changes) - added} removed, in {_plural(scenes, 'scene')}.")
        placed = [scene for p in o.patched for scene in p.placed]
        if placed:
            lines.append(f"  Placed {_plural(len(placed), 'scene')} in "
                         f"{_plural(sum(bool(p.placed) for p in o.patched), 'registry', 'registries')} the way legacy "
                         f"SexLab did (still the SLAL pack's own offsets): {placement_counts(placed)}.")
        lines.append("    By mod:")
        for mod, items in by_mod(o.patched):
            placed_here = sum(len(p.placed) for p in items)
            lines.append(f"      {mod}: {_plural(len(items), 'registry', 'registries')}, "
                         f"+{sum(p.added for p in items)} -{sum(p.removed for p in items)}"
                         + (f", {_plural(placed_here, 'scene')} placed" if placed_here else ""))
        lines.append("    By action log:")
        for f in o.logs:
            items = [c for c in changes if c.log == f.path.name]
            text = (f"+{sum(c.added for c in items)} -{sum(not c.added for c in items)}" if items
                    else "no changes (already in the registries, or for scenes not installed)")
            lines.append(f"      {f.path.name}: {text}")
        top = tag_counts(o.patched)
        if top:
            shown = ", ".join(f"{tag} x{count}" for tag, count in top[:12])
            lines.append(f"    Tags: {shown}{f', and {len(top) - 12} more' if len(top) > 12 else ''}")
    elif not o.logs:
        lines.append("  Nothing to patch: no action logs were read.")
    elif not o.registries:
        lines.append("  Nothing to patch: no registries in the load order.")
    else:
        lines.append(f"  Nothing to patch: all {_plural(o.registries, 'registry', 'registries')} already match the logs.")

    if o.left_alone_packs or o.left_alone_registries:
        lines.append(f"  Left alone (unticked): {_plural(len(o.left_alone_packs), 'SLAL pack')}, "
                     f"{_plural(len(o.left_alone_registries), 'registry', 'registries')}.")

    if o.produced:
        scenes = sum(len(p.scenes) for p in o.produced)
        lines.append(f"  Converted {_plural(len(o.produced), 'SLAL json')} into new registries ({_plural(scenes, 'scene')}):")
        groups: dict[str, list[convert.Produced]] = {}
        for p in o.produced:
            groups.setdefault(p.module, []).append(p)
        for mod, items in groups.items():
            lines.append(f"      {mod}: {', '.join(p.slr_rel.rsplit('/', 1)[-1] for p in items)}")
        left = sum(len(p.left_out) for p in o.produced)
        if left:
            lines.append(f"    {_plural(left, 'animation')} left out (unticked; listed in the details).")
        if reconverted:
            lines.append("    A re-conversion takes its tags only from the logs read in this run.")
    elif o.would_convert:
        names = ", ".join(name for name, _ in o.would_convert[:8])
        lines.append(f"  Would convert {_plural(len(o.would_convert), 'SLAL json')}: {names}"
                     f"{' ...' if len(o.would_convert) > 8 else ''}")
    elif not o.options.convert:
        lines.append("  Converting is off.")
    elif not o.partial:
        lines.append("  Every SLAL pack already has a conversion.")

    for json_name, rel, dropped in o.reconvert_drops:
        lines.append(f"  Re-converting {json_name} drops {_plural(len(dropped), 'scene')} {rel.rsplit('/', 1)[-1]} has "
                     f"that the installed SLAL json does not (an older pack winning?); listed in the details.")
    if o.partial:
        missing = sum(len(p.missing) for p in o.partial)
        names = ", ".join(f"{p.json_name} ({len(p.missing)})" for p in o.partial)
        lines.append(f"  {_plural(len(o.partial), 'SLAL json is', 'SLAL jsons are')} only partly converted "
                     f"({_plural(missing, 'animation')} in no registry; re-convert to add them): {names}")
    if o.unmatched:
        lines.append(f"  {_plural(len(o.unmatched), 'scene')} named in the logs are not installed (listed in the details).")
    if o.zaz_unconverted:
        mod = "" if "zaz animation pack" in o.zaz_unconverted.lower() else f" ({o.zaz_unconverted})"
        lines.append(f"  ZaZ Animation Pack{mod} has no P+ registry, so its scenes are not in the game. "
                     "It is no SLAL pack: ZaZ registers its scenes with its own script, which P+ does not run, so "
                     "there is nothing to convert. Install an SLSB conversion of ZaZ; slsbPatcher then patches it "
                     "like any other registry.")
    if o.skipped_official:
        lines.append(f"  {_plural(o.skipped_official, 'log line')} naming P+ official tags were left out of the patch.")
    if o.problems:
        lines.append(f"  {_plural(len(o.problems), 'problem')}, listed at the end.")

    if o.options.dry_run:
        lines.append("  Preview only: nothing was written.")
    elif o.out:
        lines.append(f"  Wrote {_plural(o.written, 'file')} to {o.out}")
        if gamedata.is_game_data(o.out):
            lines.append("  That is the game's Data folder: the files went in beside everything else there.")
        elif mo2_place(o.out) == "overwrite":
            lines.append("  That is MO2's overwrite. To keep it apart, set this executable's \"Create files in mod instead "
                         "of overwrite\" to an empty mod at the highest priority.")
        elif mo2_place(o.out) == "mod":
            lines.append("  That is the MO2 mod this executable creates files in: keep it enabled at the highest priority.")
        else:
            lines.append("  Install that folder as a mod with the highest priority (MO2: bottom of the left pane).")
        lines.append("  Keep the mods it was made from enabled: the output holds only the files that changed.")
        if o.converted:
            lines.append("  It holds new conversions: run Pandora (or Nemesis) afterwards, and keep the SLAL packs installed.")
        if o.options.zip:
            lines.append(f"  Packed {zip_path(o.out)}")
    else:
        lines.append("  Nothing to write.")
    lines.append(f"  ({seconds:.1f} s)")
    return lines


def _details(o: Outcome, data: gamedata.GameData, replaced: dict[int, str]) -> list[str]:
    lines = ["DETAILS", "", f"Inputs: {', '.join(str(p) for p in o.options.inputs)} ({len(data.layers)} mods/folders)"]
    if gamedata.under_mo2_vfs():
        lines.append("  started from MO2: its virtual file system is active")
    for layer in data.skipped_outputs:
        lines.append(f"  skipped {layer.name}: an earlier slsbPatcher output, so its originals are patched instead")
    lines += ["", f"Action logs: {len(o.logs)}"]
    for f in o.logs:
        lines.append(f"  {f.label}: {len(f.lines)} lines, {f.adds} AddTag, {f.removes} RemoveTag ({f.stage_labels} stage labels); "
                     f"skipped {f.official_tags} P+ official tags, {f.disables} Disable, {f.comments} comments, {f.invalid} invalid")
    lines += ["", f"Existing conversions: {o.registries} registries"]
    for name in replaced.values():
        lines.append(f"  re-converted from {name}, not patched")
    for p in o.patched:
        lines.append(f"  patched {p.rel} ({p.mod}): +{p.added} -{p.removed}"
                     + (f", {_plural(len(p.placed), 'scene')} placed" if p.placed else ""))
        lines.extend(f"      {change}  [{change.log}]" for change in p.changes)
        lines.extend(f"      placed {scene}" for scene in p.placed)
        if p.project_rel:
            lines.append(f"      and its project {p.project_rel}")
    if o.options.patch:
        lines.append(f"  {o.up_to_date} already up to date")
    for rel in o.left_alone_registries:
        lines.append(f"  {rel}: left alone (unticked)")
    lines += ["", "SLAL animation jsons:"]
    for name in o.left_alone_packs:
        lines.append(f"  {name}: left alone (unticked)")
    for json_name, rel, dropped in o.reconvert_drops:
        lines.append(f"  re-converting {json_name} drops these scenes of {rel}, not in the SLAL json: {', '.join(dropped)}")
    for p in o.produced:
        lines.append(f"  converted {p.json_name} ({p.module}) -> {p.slr_rel}, {len(p.scenes)} scenes")
        if p.left_out:
            lines.append(f"      left out: {', '.join(p.left_out)}")
    for name, mod in o.would_convert:
        lines.append(f"  would convert {name} ({mod})")
    for p in o.partial:
        lines.append(f"  {p.json_name} ({p.mod}): {p.covered} of {p.total} animations are in an installed registry; "
                     f"not in one: {', '.join(p.missing[:10])}{' ...' if len(p.missing) > 10 else ''}")
    if o.unmatched:
        lines += ["", f"{len(o.unmatched)} scenes named in the action logs are in no registry or conversion:"]
        lines.extend(f"  {name}" for name in o.unmatched[:MAX_NAMES])
        if len(o.unmatched) > MAX_NAMES:
            lines.append(f"  ... and {len(o.unmatched) - MAX_NAMES} more")
    if o.skipped_official:
        lines += ["", f"{o.skipped_official} action log lines name a P+ official tag and were not patched in "
                      "(turn on official tags to apply them scene-wide). New conversions read them as Scene Builder does."]
    if o.problems:
        lines += ["", "Problems:"] + [f"  {p}" for p in o.problems]
    return lines
