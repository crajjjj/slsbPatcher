"""Check a Scene Builder bump: does the new `convert` still hand slsb-convert.py the same input?

    py scripts/compare_scene_builders.py OLD_CLI NEW_CLI WORK_DIR PACK_DIR...

Each SLAL pack (a folder with SLAnims/json) is staged the way slsbPatcher stages it, converted
with both CLIs, and both projects go through convert._as_scene_builder_2. The two results
must match field for field (scene and stage ids and stage names aside); every difference is
counted by field, with examples. Exit code 1 when anything differs.
"""
from __future__ import annotations

import collections
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from slsbpatcher import convert, scenebuilder  # noqa: E402
from slsbpatcher.vendor import slsb_convert as sc  # noqa: E402


def stage(pack: Path, module: Path) -> list[Path]:
    jsons = []
    for path in pack.rglob("*"):
        rel = path.relative_to(pack).as_posix().lower()
        if path.is_file() and ((rel.startswith("slanims/json/") and rel.endswith(".json"))
                               or (rel.startswith("slanims/source/") and rel.endswith(".txt"))
                               or (rel.startswith("meshes/actors/") and rel.endswith("_list.txt"))):
            target = module / path.relative_to(pack)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(convert._read_text(path), encoding="utf-8")
            if rel.startswith("slanims/json/"):
                jsons.append(target)
    return jsons


def canon(project: dict) -> tuple[dict, dict]:
    """The project without ids, and its scenes by (name, first event), several if they share one."""
    scenes = {}
    for scene in project.pop("scenes", {}).values():
        index = {st["id"]: i for i, st in enumerate(scene.get("stages", []))}
        graph = {index.get(k, -1): sorted(index.get(d, -1) for d in node.get("dest", []))  # -1: no such stage
                 for k, node in scene.pop("graph", {}).items()}
        scene["root"] = index.get(scene.get("root"))
        scene.pop("id", None)
        scene["graph"] = graph
        for st in scene.get("stages", []):
            st.pop("id", None)
            st.pop("name", None)
        first = convert._first_event(scene["stages"][0]).lower() if scene.get("stages") else ""
        scenes.setdefault((scene.get("name"), first), []).append(scene)
    project.pop("prefix_hash", None)
    return project, scenes


def walk(a, b, path: str, diffs: collections.Counter, examples: dict) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for key in set(a) | set(b):
            if key not in a or key not in b:
                where = f"{path}.{key} ({'new' if key not in a else 'old'} only)"
                diffs[where] += 1
                examples[where].append(a.get(key, b.get(key)))
            else:
                walk(a[key], b[key], f"{path}.{key}", diffs, examples)
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b) and a and isinstance(a[0], dict):
        for x, y in zip(a, b):
            walk(x, y, path + "[]", diffs, examples)
    elif a != b:
        diffs[path] += 1
        examples[path].append((a, b))


def main() -> int:
    if len(sys.argv) < 5:
        print(__doc__)
        return 2
    old_cli, new_cli, work = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    convert._configure_converter(old_cli, work / "tmp", None, False, {}, [])
    diffs, examples, count = collections.Counter(), collections.defaultdict(list), 0
    for pack in map(Path, sys.argv[4:]):
        module = work / "stage" / pack.name
        shutil.rmtree(module, ignore_errors=True)
        jsons = stage(pack, module)
        sc.StoredData.reset_stored_data()
        sc.ConvertUtils.execute_slal_parsers(module)
        sc.Editors.fix_slal_jsons(module)
        by_stem = {convert._scene_builder_stem(path).lower(): path for path in jsons}
        results = {}
        for side, cli in (("old", old_cli), ("new", new_cli)):
            out = work / side / pack.name
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir(parents=True)
            for path in jsons:
                target = out / f"{convert._scene_builder_stem(path)}.slsb.json"
                scenebuilder.import_slal(cli, path, target, work / "scene_builder")
            convert._as_scene_builder_2(out, by_stem)
            results[side] = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in out.glob("*.slsb.json")}
        for name in sorted(set(results["old"]) | set(results["new"])):
            if name not in results["old"] or name not in results["new"]:
                diffs["project missing on one side"] += 1
                examples["project missing on one side"].append(name)
                continue
            count += 1
            old, old_scenes = canon(results["old"][name])
            new, new_scenes = canon(results["new"][name])
            walk(old, new, "project", diffs, examples)
            for key in set(old_scenes) | set(new_scenes):
                olds, news = old_scenes.get(key, []), new_scenes.get(key, [])
                if len(olds) != len(news):
                    diffs["scene missing on one side"] += 1
                    examples["scene missing on one side"].append((name, key, len(olds), len(news)))
                    continue
                for old_scene, new_scene in zip(olds, news):
                    walk(old_scene, new_scene, "scene", diffs, examples)
        print(f"{pack.name}: {len(jsons)} json")
    print(f"{count} projects compared")
    for where, n in sorted(diffs.items(), key=lambda item: -item[1]):
        print(f"{n:7d}  {where}  e.g. {json.dumps(examples[where][:3], default=str)[:300]}")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
