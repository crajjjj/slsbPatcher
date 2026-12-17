"""Fresh SLAL to SLSB conversions with Scene Builder's own SLAL import.

Scene Builder's CLI (3.1.2 or later) makes every conversion decision: tags (with the SLATE
action logs), futa and the other position flags, furniture, offsets, anim objects, timers,
events. This module adds what a load order needs around it:

* a pack is copied into a staging folder first (jsons, source txts, FNIS lists), so a pack
  spread over several mods converts as the load order has it;
* the action logs go to Scene Builder under file names it reads (it skips other names);
* an earlier conversion's pack hash, scene ids and stage ids are kept (`_keep_ids`), so P+
  keeps the settings players saved for the pack's scenes;
* a re-conversion takes the place of the registry it replaces.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import scenebuilder
from .actionlog import LogFile
from .gamedata import GameData, Layer, Winner

log = logging.getLogger("slsbpatcher")


@dataclass
class Job:
    layer: Layer                  # the mod (pack) the SLAL jsons come from
    jsons: list[Winner]
    # json stem (lower) -> (registry rel path, its project's rel path or "") the conversion overwrites
    replace: dict[str, tuple[str, str]] = field(default_factory=dict)


@dataclass
class Produced:
    module: str
    json_name: str
    pack_name: str
    slr_rel: str
    scenes: list[str]
    left_out: list[str] = field(default_factory=list)  # animations the user left out of the conversion


@dataclass
class Result:
    files: dict[str, Path] = field(default_factory=dict)  # Data-relative path -> file in the work folder
    produced: list[Produced] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def animation_key(name: str) -> str:
    """An animation name as the leave-out list matches it: lower case, runs of spaces as one."""
    return " ".join(str(name).split()).lower()


def left_out(name: str, patterns: list[str]) -> bool:
    """Whether the leave-out list names this animation; `*` in a pattern matches any text."""
    key = animation_key(name)
    for pattern in map(animation_key, patterns):
        if pattern == key or ("*" in pattern and re.fullmatch(".*".join(map(re.escape, pattern.split("*"))), key)):
            return True
    return False


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _stage(job: Job, data: GameData, folder: Path) -> list[Path]:
    """Copy what the import reads of one pack into `folder`, as UTF-8 without BOM."""
    staged = []
    for winner in job.jsons:
        target = folder / winner.rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_read_text(winner.path), encoding="utf-8")
        staged.append(target)
    for winner in data.files("slanims/source/", ".txt", job.layer) + data.files("meshes/actors/", "_list.txt", job.layer):
        target = folder / winner.rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_read_text(winner.path), encoding="utf-8")
    return staged


def _write_logs(files: list[LogFile], folder: Path) -> Path | None:
    """The action logs as files Scene Builder reads, in their order, or None when there are none.

    Its `--slate-dir` reads only `slate_actionlog*.json` and `hentairim*.json`; slsbPatcher
    takes a log under any name.
    """
    shutil.rmtree(folder, ignore_errors=True)
    if not files:
        return None
    folder.mkdir(parents=True)
    for index, log_file in enumerate(files):
        text = json.dumps({"stringList": {"slate.actionlog": log_file.lines}}, ensure_ascii=False)
        (folder / f"slate_actionlog_{index:03d}.json").write_text(text, encoding="utf-8")
    return folder


def _animation_names(stage: dict) -> set[str]:
    """The names the stage's first animation goes by, lower case: its event (the .hkx stem
    since Scene Builder 3.1.2) and its SLAL id (`event_name`; older conversions' event)."""
    try:
        position = stage["positions"][0]
    except (KeyError, IndexError, TypeError):
        return set()
    names = {str(event) for event in position.get("event", [])[:1]}
    names.add(str(position.get("slal_opts", {}).get("event_name", "")))
    return {name.lower() for name in names if name}


def _same_animation(a: dict, b: dict) -> bool:
    return bool(_animation_names(a) & _animation_names(b))


def _keep_stage_ids(scene: dict, old: dict) -> int:
    """Give `scene`'s stages the ids of `old`'s, in order, when both have the same number of
    stages and every stage starts on the same animation. Returns the number of stages."""
    stages, old_stages = scene.get("stages", []), old.get("stages", [])
    if len(stages) != len(old_stages) or not all(_same_animation(a, b) for a, b in zip(stages, old_stages)):
        return 0
    ids = {new["id"]: prev["id"] for new, prev in zip(stages, old_stages)}
    for stage in stages:
        stage["id"] = ids[stage["id"]]
    scene["root"] = ids.get(scene.get("root"), scene.get("root"))
    scene["graph"] = {ids.get(key, key): {**node, "dest": [ids.get(d, d) for d in node.get("dest", [])]}
                      for key, node in scene.get("graph", {}).items()}
    return len(stages)


def _keep_ids(project: dict, previous: dict) -> tuple[int, int]:
    """Take the pack hash, scene ids and stage ids of `previous`, an earlier conversion of the
    same pack, and its author when this one has none. Returns the scenes and stages kept.

    P+ keeps a player's settings for a pack in `<pack>_<hash>.yaml`, scenes switched off by
    scene id and adjusted offsets by stage id, so new ids drop them. A scene takes the id of
    the earlier scene with the same name that starts on the same animation, each earlier id
    at most once; its stages take theirs when they still line up one to one.
    """
    project["prefix_hash"] = previous.get("prefix_hash") or project.get("prefix_hash")
    if not str(project.get("pack_author") or "").strip():
        project["pack_author"] = previous.get("pack_author") or ""
    old_scenes = list(previous.get("scenes", {}).values())
    taken: set[str] = set()
    scenes: dict[str, dict] = {}
    kept_scenes = kept_stages = 0
    for scene in project.get("scenes", {}).values():
        old = next((o for o in old_scenes if o.get("id") and o["id"] not in taken and o.get("name") == scene.get("name")
                    and o.get("stages") and scene.get("stages") and _same_animation(scene["stages"][0], o["stages"][0])),
                   None)
        if old is not None:
            taken.add(old["id"])
            scene["id"] = old["id"]
            kept_scenes += 1
            kept_stages += _keep_stage_ids(scene, old)
        scenes[scene["id"]] = scene
    project["scenes"] = scenes
    return kept_scenes, kept_stages


def _fnis_mod_name(project: dict) -> str:
    """Scene Builder's Package::fnis_mod_name: the animation folder, else the pack name."""
    return (str(project.get("anim_dir_name") or "").strip() or str(project.get("pack_name") or "").strip()
            or str(project.get("prefix_hash", "")))


def _slr_stem(project: dict) -> str:
    """Scene Builder's Package::slr_file_stem (with sanitize_slr_version)."""
    version = "".join(c if (c.isascii() and c.isalnum()) or c in "_-." else "_"
                      for c in (project.get("pack_version") or "").strip()).strip("_.")
    version = "_".join(part for part in version.split("_") if part)
    name = _fnis_mod_name(project)
    return f"{name}_{version}" if version else name


def run(jobs: list[Job], data: GameData, work: Path, exe: Path, previous: dict[str, dict],
        logs: list[LogFile], author: str | None = None, skip_animations: list[str] | None = None) -> Result:
    """Convert every job; `skip_animations` names (or patterns of) animations to leave out.

    A left-out animation's scene is dropped before Scene Builder builds the registry, so it
    gets no FNIS entry or behavior either.
    """
    result = Result()
    scratch = work / "scene_builder"
    slate_dir = _write_logs(logs, work / "slate")
    for index, job in enumerate(jobs):
        module = work / "stage" / f"{index:03d}"
        projects = work / "projects" / f"{index:03d}"
        module_out = work / "out" / f"{index:03d}"
        try:
            log.info("converting %s: %s", job.layer.name, ", ".join(w.path.name for w in job.jsons))
            staged = _stage(job, data, module)
            module_out.mkdir(parents=True, exist_ok=True)
            folders: dict[str, Path] = {}  # animation folder (lower) -> the json converted into it
            for path in staged:
                project_path = projects / f"{path.stem}.slsb.json"
                scenebuilder.import_slal(exe, path, project_path, scratch, slate_dir)
                project = json.loads(project_path.read_text(encoding="utf-8"))
                kept, dropped = {}, []
                for key, scene in project.get("scenes", {}).items():
                    if left_out(scene.get("name", ""), skip_animations or []):
                        dropped.append(scene.get("name", ""))
                    else:
                        kept[key] = scene
                if dropped:
                    project["scenes"] = kept
                    log.info("  %s: left out %d animation%s", path.name, len(dropped), "" if len(dropped) == 1 else "s")
                    if not kept:
                        continue
                folder = _fnis_mod_name(project)
                if folder.lower() in folders:
                    # One registry and one FNIS list per animation folder: the second would overwrite.
                    result.errors.append(f"{job.layer.name}: {path.name} not converted: it shares the animation "
                                         f"folder {folder} with {folders[folder.lower()].name}")
                    continue
                folders[folder.lower()] = path
                old = previous.get(project.get("pack_name"))
                if old:
                    same_scenes, same_stages = _keep_ids(project, old)
                    log.info("  %s: kept the pack hash and the ids of %d of %d scenes and %d stages of the earlier "
                             "conversion", path.name, same_scenes, len(project.get("scenes", {})), same_stages)
                if author:
                    project["pack_author"] = author
                project_path.write_text(json.dumps(project, indent=2), encoding="utf-8")
                scenebuilder.build(exe, project_path, module_out, scratch)

                slr_rel = f"SKSE/SexLab/Registry/{_slr_stem(project)}.slr"
                source_rel = f"SKSE/SexLab/Registry/Source/{folder}.slsb.json"
                target, target_source = job.replace.get(path.stem.lower(), ("", ""))
                if target:
                    # A re-conversion takes the place of the registry it replaces, so the
                    # old file is overridden instead of loading next to the new one.
                    built = module_out / slr_rel
                    slr_rel = target
                    (module_out / target).parent.mkdir(parents=True, exist_ok=True)
                    built.replace(module_out / target)
                    source_rel = target_source or source_rel
                (module_out / source_rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(project_path, module_out / source_rel)
                names = sorted(scene.get("name", "") for scene in project.get("scenes", {}).values())
                result.produced.append(Produced(job.layer.name, path.name, project.get("pack_name", ""), slr_rel,
                                                names, sorted(dropped)))

            taken = {rel.lower() for rel in result.files}
            for path in sorted(p for p in module_out.rglob("*") if p.is_file()):
                rel = path.relative_to(module_out).as_posix()
                if rel.lower() in taken:
                    result.errors.append(f"{job.layer.name}: {rel} is also produced by another pack; kept the first one")
                    continue
                result.files[rel] = path
        except Exception as error:  # one broken pack must not stop the others
            log.debug("conversion failed", exc_info=True)
            result.errors.append(f"{job.layer.name}: conversion failed: {error}")
    shutil.rmtree(scratch, ignore_errors=True)
    return result
