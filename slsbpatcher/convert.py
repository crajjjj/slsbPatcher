"""Fresh SLAL to SLSB conversions, driving the vendored slsb-convert.py.

The tag, position and furniture logic is slsb-convert.py's own (vendor/slsb_convert.py,
unchanged). This module replaces its plumbing (`ConvertMain.do_convert_single`):

* a pack is copied into a staging folder first, so the converter's in-place json fixes
  never touch the installed pack;
* Scene Builder 3's CLI does convert / build, and its own behavior generator replaces
  FNIS for Modders, hkxconv and the base game replica;
* what Scene Builder 3's `convert` does beyond reading the SLAL json is undone before
  the script edits the project, so the script sees the input it was written for (see
  `_as_scene_builder_2`);
* scene AND stage ids of an earlier conversion are kept (the script keeps scene ids only);
* Scene Builder 3's placement fixes the script lacks are applied after it: legacy
  stage centering, and InvisFurn scenes put on their furniture and its marker (see
  `_legacy_offsets`).
"""
from __future__ import annotations

import io
import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import scenebuilder
from .gamedata import GameData, Layer, Winner
from .vendor import slsb_convert as sc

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


@dataclass
class Result:
    files: dict[str, Path] = field(default_factory=dict)  # Data-relative path -> file in the work folder
    produced: list[Produced] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _stage(job: Job, data: GameData, folder: Path) -> list[Path]:
    """Copy what the converter reads of one pack into `folder`, as UTF-8 without BOM."""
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


def _zero() -> dict:
    return {"x": 0.0, "y": 0.0, "z": 0.0, "r": 0.0}


def _first_event(stage: dict) -> str:
    try:
        return stage["positions"][0]["event"][0]
    except (KeyError, IndexError, TypeError):
        return ""


def _scene_builder_stem(slal_json: Path) -> str:
    """The stem of the file Scene Builder's `convert` writes for a SLAL json.

    It takes the json's stem and sets the extension `slsb.json`, which in Rust replaces a
    dotted part of that stem too: `Pack.v2.json` becomes `Pack.slsb.json`.
    """
    return Path(slal_json.stem).stem


def _read_slal(slal_json: Path) -> tuple[str, dict[tuple[str, str], dict]]:
    """A SLAL json's pack name, and its animations by (name, first event in lower case)."""
    data = json.loads(slal_json.read_text(encoding="utf-8"))
    animations = {}
    for animation in data.get("animations", []):
        try:
            first = str(animation["actors"][0]["stages"][0]["id"])
        except (KeyError, IndexError, TypeError):
            first = ""
        animations.setdefault((str(animation.get("name", "")), first.lower()), animation)
    return str(data.get("name", "")), animations


def _slal_tags(animation: dict) -> list[str]:
    """SLAL tags as the raw import reads them: lower case, split on commas, trimmed."""
    return [tag.strip() for tag in str(animation.get("tags") or "").lower().split(",") if tag.strip()]


_FEMALE = ("female", "creaturefemale")


def _as_scene_builder_2(temp_dir: Path, slal_jsons: dict[str, Path]) -> None:
    """Turn Scene Builder 3's `convert` output back into the plain SLAL import.

    slsb-convert.py was written against the Scene Builder 2 exe, whose `convert` only read
    the SLAL json; the script then makes every tag, futa, flag, furniture, anim object,
    timer and offset decision itself. Scene Builder 3 runs its own port of those rules
    inside `convert`, so they would apply twice, and it also:

    * names each event after the .hkx it plays. The script finds anim objects by the SLAL
      event and matches an earlier conversion's scene ids by it, so the SLAL id comes back;
    * keeps the SLAL tags on the scene only, where the script reads them from each stage;
    * applies a stage timer to two stages (it takes 1-based and 0-based stage numbers).

    `slal_jsons` maps each output's stem (lower case, see `_scene_builder_stem`) to the
    staged SLAL json it came from: the raw tags and actor types are read from there, since
    the import has changed them.
    """
    for path in temp_dir.glob("*.slsb.json"):
        project = json.loads(path.read_text(encoding="utf-8"))
        project.pop("anim_dir_name", None)  # pack_name already holds the folder the script chose
        stem = path.name[:-len(".slsb.json")]
        if stem.lower() not in slal_jsons:
            raise ValueError(f"{path.name}: no SLAL json was converted to it")
        _, animations = _read_slal(slal_jsons[stem.lower()])
        for scene in project.get("scenes", {}).values():
            stages = scene.get("stages", [])
            for stage in stages:
                extra = stage.setdefault("extra", {})
                extra["fixed_len"] = 0.0
                extra.pop("sound", None)
                for position in stage.get("positions", []):
                    event = position.pop("event_name", "")
                    if event:
                        position["event"] = [event]
                    position.pop("foot_ik_disable", None)
                    position["anim_obj"] = ""
                    position["tags"] = []
                    position["offset"] = _zero()
            name = scene.get("name", "")
            animation = animations.get((name, _first_event(stages[0]).lower() if stages else ""))
            if animation is None:
                raise ValueError(f"{stem}: scene {name!r} is not in its SLAL json")
            tags = _slal_tags(animation)
            for stage in stages:
                stage["tags"] = list(tags)
            scene["tags"] = []
            scene["private"] = False
            scene["furniture"] = {"furni_types": ["None"], "allow_bed": False, "offset": _zero()}
            actors = animation.get("actors", [])
            for n, position in enumerate(scene.get("positions", [])):
                kind = str(actors[n].get("type", "male")).lower() if n < len(actors) else "male"
                position["sex"] = {"male": kind not in _FEMALE, "female": kind in _FEMALE, "futa": False}
                position.update(scale=1.0, submissive=False, vampire=False, dead=False)
        path.write_text(json.dumps(project, indent=2), encoding="utf-8")


# P+ furniture types for an InvisFurn scene, from Scene Builder 3's invisfurn_furniture_types:
# its FurnitureMarkerSex tag first, else a word in its name, first match wins.
_BEDS = ["BedRoll", "BedSingle", "BedDouble"]
_WALLS = ["Wall", "Railing"]
_THRONES = ["Throne", "ThroneRiften", "ThroneNordic"]
_CHAIRS = ["Chair", "ChairCommon", "ChairWood", "ChairBar", "ChairNoble", "ChairMisc", *_THRONES]
_BENCHES = ["Bench", "BenchNoble"]
_FURNITURE_TAGS = [
    (("counter",), ["TableCounter"]), (("table",), ["Table"]), (("wall", "wallbaseboard"), _WALLS),
    (("alchemywb",), ["CraftAlchemy"]), (("enchantingwb",), ["CraftEnchanting"]),
    (("workbench",), ["CraftWorkbench"]), (("throne", "throneriften", "thronenordic"), _THRONES),
    (("bench", "benchcommon", "benchnoble4"), _BENCHES),
    (("chair", "chairgeneric", "chairlowback", "chairbackless", "chairnoble"), _CHAIRS),
    (("bed", "doublebed", "doublebeds"), _BEDS),
]
_FURNITURE_WORDS = [("counter", ["TableCounter"]), ("alchemy", ["CraftAlchemy"]), ("enchant", ["CraftEnchanting"]),
                    ("workbench", ["CraftWorkbench"]), ("table", ["Table"]), ("wall", _WALLS),
                    ("throne", _THRONES), ("bench", _BENCHES), ("chair", _CHAIRS), ("bed", _BEDS)]

# FurnitureMarkerSex marker origins relative to P+'s furniture anchor, by the furniture they
# stand on, from Scene Builder 3 (package/slal/offsets.rs, measured on FurnitureMarkerSex's
# marker*.nif meshes). Chairs and beds have mixed conventions and get none.
_MARKERS = {
    "TableCounter": (0.0, -22.1, 0.0, 0.0), "Table": (0.0, -22.9, 0.0, 0.0),
    **dict.fromkeys(_WALLS, (0.0, -28.5, 0.0, 0.0)),
    "CraftAlchemy": (0.0, -18.3, 0.0, 0.0), "CraftEnchanting": (0.0, -16.7, 0.0, 0.0),
    "CraftWorkbench": (0.0, -22.9, 0.0, 0.0),
    **dict.fromkeys(_BENCHES, (0.0, 36.0, 0.0, 180.0)), **dict.fromkeys(_THRONES, (0.0, 49.0, 0.0, 180.0)),
}


def _is_invisfurn(pack_names: tuple[str, ...], scene_name: str, slal_tags: list[str]) -> bool:
    """Scene Builder 3's test, on the SLAL tags: slsb-convert.py's own (`inv` anywhere) is wider."""
    return bool({tag.lower() for tag in slal_tags} & {"invisfurn", "invfurn", "invisible obj"}
                or any("invis" in name.lower() for name in (*pack_names, scene_name)))


def _furniture_types(scene_name: str, slal_tags: list[str]) -> list[str] | None:
    """The P+ furniture an InvisFurn scene belongs on (Scene Builder 3's invisfurn_furniture_types)."""
    tags_lower = {tag.lower() for tag in slal_tags}
    found = next((types for names, types in _FURNITURE_TAGS if tags_lower.intersection(names)), None)
    if found is None:
        name = scene_name.lower()
        found = next((types for word, types in _FURNITURE_WORDS if word in name), None)
    return list(found) if found else None


def _marker_offset(furni_types: list[str]) -> dict | None:
    """The marker an InvisFurn scene on this furniture was aligned to, or None.

    Taken from the furniture the scene ends up with, so the two always agree. Scene Builder 3
    picks them separately, which gives a chair scene tagged "bench" the bench marker.
    """
    markers = {_MARKERS.get(kind) for kind in furni_types}
    if len(markers) != 1 or None in markers:
        return None
    return dict(zip("xyzr", markers.pop()))


def _center_adjust(positions: list[dict]) -> bool:
    """Legacy SexLab's sslBaseAnimation.CalcCenterAdjuster, baked into the forward offsets."""
    if len(positions) <= 1:
        return False
    adjuster = 0.0
    for position in reversed(positions):  # the first strictly largest |forward|, counting down
        forward = position["offset"]["y"]
        if abs(forward) > abs(adjuster):
            adjuster = forward
    shift = adjuster * -0.5
    if shift == 0:
        return False
    for position in positions:
        position["offset"]["y"] += shift
    return True


def _legacy_offsets(edited_dir: Path, slal_jsons: dict[str, Path]) -> tuple[int, int, int]:
    """Apply the legacy SexLab placement rules that slsb-convert.py leaves out.

    * Legacy SexLab moves every actor of a multi-actor stage by minus half the largest
      forward offset (CalcCenterAdjuster); SLAL authors placed their actors with that in
      effect, and P+ uses offsets as they are (its CalcCenterAdjuster returns 0).
    * An InvisFurn scene the script left without furniture (it reads only bed, chair, wall,
      table and counter, and only from the scene name) gets the furniture its
      FurnitureMarkerSex tag or name points at: benches, thrones, crafting stations too.
    * An InvisFurn scene was aligned to a FurnitureMarkerSex marker, whose origin sits off
      the surface P+ anchors furniture scenes on; the scene's furniture offset makes up the
      difference.

    Scene Builder 3's own SLAL import applies all three, and decides what is InvisFurn from
    the SLAL tags, so these do too (`slal_jsons` as for `_as_scene_builder_2`). Returns the
    counts of stages centered, scenes given furniture and scenes moved to their marker.
    """
    stages_moved = furnished = scenes_moved = 0
    for path in edited_dir.glob("*.slsb.json"):
        project = json.loads(path.read_text(encoding="utf-8"))
        slal_json = slal_jsons.get(path.name[:-len(".slsb.json")].lower())
        slal_name, animations = _read_slal(slal_json) if slal_json else ("", {})
        pack_names = (slal_name, project.get("pack_name", ""))
        changed = False
        for scene in project.get("scenes", {}).values():
            stages = scene.get("stages", [])
            centered = sum(_center_adjust(stage.get("positions", [])) for stage in stages)
            stages_moved += centered
            changed = changed or centered > 0
            name = scene.get("name", "")
            animation = animations.get((name, _first_event(stages[0]).lower() if stages else ""))
            if animation is None or not _is_invisfurn(pack_names, name, _slal_tags(animation)):
                continue
            furniture = scene.setdefault("furniture", {})
            types = furniture.get("furni_types") or ["None"]
            if types == ["None"]:
                types = _furniture_types(name, _slal_tags(animation))
                if not types:
                    continue
                furniture["furni_types"] = types
                furnished += 1
                changed = True
            marker = _marker_offset(types)
            if marker and furniture.get("offset", _zero()) == _zero():
                furniture["offset"] = marker
                scenes_moved += 1
                changed = True
        if changed:
            path.write_text(json.dumps(project, indent=2), encoding="utf-8")
    return stages_moved, furnished, scenes_moved


def _keep_stage_ids(edited_dir: Path, previous: dict[str, dict]) -> int:
    """Reuse an earlier conversion's stage ids for scenes whose scene id was reused.

    P+ keys saved per-stage offsets by stage id, so a new id loses them. A stage keeps
    its old id only when the scene has the same number of stages and every stage starts
    on the same animation event.
    """
    kept = 0
    for path in edited_dir.glob("*.slsb.json"):
        project = json.loads(path.read_text(encoding="utf-8"))
        old_project = previous.get(project.get("pack_name"))
        if not old_project:
            continue
        old_scenes = {scene.get("id", key): scene for key, scene in old_project.get("scenes", {}).items()}
        changed = False
        for scene in project.get("scenes", {}).values():
            old = old_scenes.get(scene.get("id"))
            if not old or len(old.get("stages", [])) != len(scene.get("stages", [])):
                continue
            pairs = list(zip(scene["stages"], old["stages"]))
            if any(_first_event(new) != _first_event(prev) for new, prev in pairs):
                continue
            mapping = {new["id"]: prev["id"] for new, prev in pairs}
            if all(a == b for a, b in mapping.items()):
                continue
            for new, prev in pairs:
                new["id"] = prev["id"]
            scene["root"] = mapping.get(scene.get("root"), scene.get("root"))
            scene["graph"] = {mapping.get(k, k): {**node, "dest": [mapping.get(d, d) for d in node.get("dest", [])]}
                              for k, node in scene.get("graph", {}).items()}
            kept += len(pairs)
            changed = True
        if changed:
            path.write_text(json.dumps(project, indent=2), encoding="utf-8")
    return kept


_OPTIONS = re.compile(r"^(\S+) -(\S+) (.*)$")


def _drop_md(module_out: Path) -> None:
    """SB3 writes `-md` into every FNIS line; SB2 did not, and the script appends it."""
    for path in module_out.rglob("*"):
        name = path.name.lower()
        if not (path.is_file() and name.startswith("fnis_") and name.endswith("_list.txt")):
            continue
        lines = []
        for line in path.read_text(encoding="utf-8").splitlines():
            match = _OPTIONS.match(line)
            if match:
                options = [o for o in match.group(2).split(",") if o.lower() != "md"]
                line = f"{match.group(1)} -{','.join(options)} {match.group(3)}" if options else f"{match.group(1)} {match.group(3)}"
            lines.append(line)
        path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))


def _slr_stem(project: dict) -> str:
    """Scene Builder's Package::slr_file_stem (with sanitize_slr_version)."""
    name = (project.get("pack_name") or "").strip() or project.get("prefix_hash", "")
    version = "".join(c if (c.isascii() and c.isalnum()) or c in "_-." else "_"
                      for c in (project.get("pack_version") or "").strip()).strip("_.")
    version = "_".join(part for part in version.split("_") if part)
    return f"{name}_{version}" if version else name


def _configure_converter(exe: Path, temp_dir: Path, author: str | None, stricter_futa: bool,
                         previous: dict[str, dict], entries: list[dict]) -> None:
    sc.Arguments.slsb_path = exe
    sc.Arguments.temp_dir = temp_dir
    sc.Arguments.author = author or "Unknown"
    sc.Arguments.stricter_futa = stricter_futa
    sc.Arguments.debug = staticmethod(lambda *content: log.debug(" ".join(map(str, content))))
    sc.StoredData.slsb_jsons_data.clear()
    for project in previous.values():
        sc.Parsers.parse_slsb_jsons(io.StringIO(json.dumps(project)))
    sc.StoredData.slate_logs_data[:] = entries
    sc.StoredData.cached_variables.clear()
    sc.StoredData.cached_variables["action_logs_found"] = bool(entries)
    sc.StoredData.processed_slal_modules.clear()


def run(jobs: list[Job], data: GameData, work: Path, exe: Path, previous: dict[str, dict], entries: list[dict],
        author: str | None = None, stricter_futa: bool = False) -> Result:
    result = Result()
    temp_dir = work / "tmp_slsb_dir"
    _configure_converter(exe, temp_dir, author, stricter_futa, previous, entries)
    for index, job in enumerate(jobs):
        module = work / "stage" / f"{index:03d}"
        module_out = work / "out" / f"{index:03d}"
        try:
            log.info("converting %s: %s", job.layer.name, ", ".join(w.path.name for w in job.jsons))
            shutil.rmtree(temp_dir, ignore_errors=True)
            (temp_dir / "edited").mkdir(parents=True)
            staged = _stage(job, data, module)
            sc.StoredData.reset_stored_data()
            sc.ConvertUtils.execute_slal_parsers(module)
            sc.Editors.fix_slal_jsons(module)
            slal_jsons: dict[str, Path] = {}
            for path in staged:
                key = _scene_builder_stem(path).lower()
                if key in slal_jsons:
                    result.errors.append(f"{job.layer.name}: {path.name} not converted: Scene Builder would "
                                         f"write it over {slal_jsons[key].name}")
                    continue
                slal_jsons[key] = path
                scenebuilder.run(exe, "convert", "--in", path, "--out", temp_dir)
            _as_scene_builder_2(temp_dir, slal_jsons)
            sc.PackageProcessor.edit_slsb_json()
            kept = _keep_stage_ids(temp_dir / "edited", previous)
            if kept:
                log.info("  kept %d stage ids of the earlier conversion", kept)
            centered, furnished, on_markers = _legacy_offsets(temp_dir / "edited", slal_jsons)
            if centered or furnished or on_markers:
                log.info("  legacy offsets: %d stages centered, %d InvisFurn scenes given furniture, "
                         "%d moved to their marker", centered, furnished, on_markers)

            registry = module_out / "SKSE" / "SexLab" / "Registry"
            module_out.mkdir(parents=True, exist_ok=True)
            for path in sorted((temp_dir / "edited").glob("*.slsb.json")):
                project = json.loads(path.read_text(encoding="utf-8"))
                scenebuilder.run(exe, "build", "--in", path, "--out", module_out)
                json_stem = path.name[:-len(".slsb.json")]
                if json_stem.lower() in slal_jsons:  # the SLAL json's own name, dots and all
                    json_stem = slal_jsons[json_stem.lower()].stem
                slr_rel = f"SKSE/SexLab/Registry/{_slr_stem(project)}.slr"
                source_rel = f"SKSE/SexLab/Registry/Source/{path.name}"
                target, target_source = job.replace.get(json_stem.lower(), ("", ""))
                if target:
                    # A re-conversion takes the place of the registry it replaces, so the
                    # old file is overridden instead of loading next to the new one.
                    built = module_out / slr_rel
                    slr_rel = target
                    (module_out / target).parent.mkdir(parents=True, exist_ok=True)
                    built.replace(module_out / target)
                    source_rel = target_source or source_rel
                (module_out / source_rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, module_out / source_rel)
                scenes = sorted(scene.get("name", "") for scene in project.get("scenes", {}).values())
                result.produced.append(Produced(job.layer.name, f"{json_stem}.json", project.get("pack_name", ""), slr_rel, scenes))

            actors = module_out / "meshes" / "actors"
            if actors.is_dir():
                _drop_md(module_out)
                sc.ConvertUtils.iter_fnis_lists(actors, None, sc.Editors.edit_output_fnis)
                scenebuilder.run(exe, "generate-behaviors", "--in", module_out)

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
        finally:
            sc.StoredData.reset_stored_data()
    shutil.rmtree(temp_dir, ignore_errors=True)
    return result
