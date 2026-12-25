"""Offline tests: registry format, action logs, patch rules. Run: py -m unittest discover tests"""
import json
import tempfile
import unittest
from pathlib import Path

from slsbpatcher import actionlog, convert, gamedata, patcher, placement, slr


def _str(text: str) -> bytes:
    raw = text.encode("utf-8")
    return len(raw).to_bytes(8, "big") + raw


def _strs(values) -> bytes:
    return len(values).to_bytes(8, "big") + b"".join(_str(v) for v in values)


def make_slr(scenes) -> bytes:
    """A format-4 registry. scenes: [(id, name, [(stage id, [events], [tags])][, furniture bits, furniture offset])]

    An event may be (event, (x, y, z, r)) to give its position an offset.
    """
    out = bytearray([4]) + _str("Pack") + _str("Author") + b"abcd" + len(scenes).to_bytes(8, "big")
    for scene_id, name, stages, *furniture in scenes:
        out += scene_id.encode() + _str(name)
        positions = len(stages[0][1])
        out += positions.to_bytes(8, "big")
        for _ in range(positions):  # race, sex, scale, flags
            out += bytes([0, 2]) + (1000).to_bytes(4, "big") + bytes([0])
        out += len(stages).to_bytes(8, "big")
        for stage_id, events, tags in stages:
            out += stage_id.encode() + len(events).to_bytes(8, "big")
            for event in events:
                event, offset = event if isinstance(event, tuple) else (event, (0.0, 0.0, 0.0, 0.0))
                out += _str(event) + bytes([0]) + slr.encode_coordinate(offset) + bytes([0x80]) + _strs([])
            out += (0).to_bytes(4, "big") + _str("") + _strs(tags)
        out += len(stages).to_bytes(8, "big")
        for i, (stage_id, _, _) in enumerate(stages):
            nxt = [stages[i + 1][0]] if i + 1 < len(stages) else []
            out += stage_id.encode() + len(nxt).to_bytes(8, "big") + b"".join(n.encode() for n in nxt)
        bits, offset = (furniture + [0, (0.0, 0.0, 0.0, 0.0)][len(furniture):])[:2]
        out += bits.to_bytes(4, "big") + bytes([0]) + slr.encode_coordinate(offset) + bytes([0])
    return bytes(out)


SAMPLE = make_slr([
    ("scene001", "Billyy Doggy", [("stage001", ["B_Doggy_A1_S1", "B_Doggy_A2_S1"], ["billyy", "rough"]),
                                  ("stage002", ["B_Doggy_A1_S2", "B_Doggy_A2_S2"], ["billyy", "rough"])]),
    ("scene002", "Other", [("stage003", ["O_A1_S1"], ["solo"])]),
])


def ops(*lines, official=False):
    log = actionlog.LogFile(Path("x.json"), "x", list(lines))
    return actionlog.build_logs([log], official).ops_by_scene()


class SlrTests(unittest.TestCase):
    def test_parse(self):
        f = slr.parse_slr(SAMPLE)
        self.assertEqual((f.version, f.name, f.author, f.prefix_hash), (4, "Pack", "Author", "abcd"))
        self.assertEqual([s.name for s in f.scenes], ["Billyy Doggy", "Other"])
        self.assertEqual(f.scenes[0].stages[1].events, ["B_Doggy_A1_S2", "B_Doggy_A2_S2"])
        self.assertIn("b_doggy_a2_s1", f.events())

    def test_unchanged_round_trip(self):
        f = slr.parse_slr(SAMPLE)
        self.assertEqual(slr.build_slr(SAMPLE, f, [[s.tags for s in sc.stages] for sc in f.scenes]), SAMPLE)

    def test_trailing_bytes_rejected(self):
        with self.assertRaises(slr.SlrError):
            slr.parse_slr(SAMPLE + b"\0")


class ActionLogTests(unittest.TestCase):
    def test_extract_with_bom_and_comments(self):
        text = '﻿{ /* c */ "stringList": { // x\n "slate.actionlog": ["AddTag,A,b", "Comment,hi"] } }'
        self.assertEqual(actionlog.extract_action_log(text), ["AddTag,A,b", "Comment,hi"])
        self.assertIsNone(actionlog.extract_action_log('{"stringList": {"other": []}}'))

    def test_semantics(self):
        log = actionlog.LogFile(Path("x"), "x", ["AddTag, Scene One ,Leg Up", "RemoveTag,Scene One,agressive",
                                                 "AddTag,Scene One,anal", "AddTag,Scene One,2asvp", "Disable,Scene One",
                                                 "nonsense"])
        logs = actionlog.build_logs([log])
        self.assertEqual([(o.remove, o.scene, o.tag, o.stage) for o in logs.ops],
                         [(False, "scene one", "legup", 0), (True, "scene one", "aggressive", 0), (False, "scene one", "2asvp", 2)])
        self.assertEqual((log.official_tags, log.disables, log.invalid, log.stage_labels), (1, 1, 1, 1))

    def test_stage_labels(self):
        self.assertEqual(actionlog.stage_of_label("3fv"), 3)
        self.assertEqual(actionlog.stage_of_label("12bsvp"), 12)
        self.assertEqual(actionlog.stage_of_label("3xyz"), 0)
        self.assertEqual(actionlog.stage_of_label("1234fv"), 0)
        self.assertEqual(actionlog.stage_of_label("fv"), 0)


class PatchTests(unittest.TestCase):
    def test_add_remove_label(self):
        data, applied = patcher.patch_slr(SAMPLE, ops("AddTag,billyy doggy,NymTag", "RemoveTag,Billyy Doggy,rough",
                                                       "AddTag,Billyy Doggy,2bsvp", "AddTag,Billyy Doggy,BILLYY"))
        f = slr.parse_slr(data)
        self.assertEqual([s.tags for s in f.scenes[0].stages], [["billyy", "nymtag"], ["billyy", "nymtag", "2bsvp"]])
        self.assertEqual([s.tags for s in f.scenes[1].stages], [["solo"]])
        self.assertEqual((applied.added, applied.removed), (2, 1))
        self.assertEqual([s.id for s in f.scenes[0].stages], ["stage001", "stage002"])

    def test_idempotent_and_untouched(self):
        once, _ = patcher.patch_slr(SAMPLE, ops("AddTag,Billyy Doggy,x"))
        twice, applied = patcher.patch_slr(once, ops("AddTag,Billyy Doggy,x"))
        self.assertEqual(once, twice)
        self.assertEqual(applied.added, 0)
        same, _ = patcher.patch_slr(SAMPLE, ops("AddTag,Nobody,x"))
        self.assertIs(same, SAMPLE)

    def test_label_for_missing_stage_goes_everywhere(self):
        data, _ = patcher.patch_slr(SAMPLE, ops("AddTag,Other,5fv"))
        self.assertEqual(slr.parse_slr(data).scenes[1].stages[0].tags, ["solo", "5fv"])

    def test_official_tags(self):
        self.assertIs(patcher.patch_slr(SAMPLE, ops("AddTag,Other,anal"))[0], SAMPLE)
        data, _ = patcher.patch_slr(SAMPLE, ops("AddTag,Other,anal", official=True))
        self.assertEqual(slr.parse_slr(data).scenes[1].stages[0].tags, ["solo", "anal"])

    def test_project_mirror(self):
        project = {"scenes": {"scene001": {"id": "scene001", "name": "Billyy Doggy",
                                           "stages": [{"tags": ["Billyy", "Rough"]}, {"tags": ["Billyy", "Rough"]}]}}}
        self.assertTrue(patcher.patch_project(project, ops("RemoveTag,Billyy Doggy,rough", "AddTag,Billyy Doggy,Leg Up")))
        self.assertEqual(project["scenes"]["scene001"]["stages"][0]["tags"], ["Billyy", "legup"])
        self.assertIn("\r\n", patcher.dump_project(project))

    def test_project_mirror_scene_tags(self):
        """Scene Builder 3 writes scene-wide tags into every stage, so they are stage tags here."""
        def project():
            return {"scenes": {"scene001": {"id": "scene001", "name": "Billyy Doggy", "tags": ["Billyy", "Rough"],
                                            "stages": [{"tags": ["rough", "1fv"]}, {"tags": []}]}}}
        unchanged = project()
        self.assertFalse(patcher.patch_project(unchanged, ops("AddTag,Billyy Doggy,billyy")))
        self.assertEqual(unchanged, project())
        removed = project()
        self.assertTrue(patcher.patch_project(removed, ops("RemoveTag,Billyy Doggy,rough")))
        scene = removed["scenes"]["scene001"]
        self.assertEqual(scene["tags"], [])
        self.assertEqual([stage["tags"] for stage in scene["stages"]], [["Billyy", "1fv"], ["Billyy"]])


class ConvertHelperTests(unittest.TestCase):
    def test_slr_stem(self):
        """Scene Builder names the registry after the animation folder, else the pack."""
        self.assertEqual(convert._slr_stem({"pack_name": "P", "anim_dir_name": " Billyy ", "pack_version": ""}), "Billyy")
        self.assertEqual(convert._slr_stem({"pack_name": " P ", "pack_version": " v1.2 beta! "}), "P_v1.2_beta")
        self.assertEqual(convert._slr_stem({"pack_name": "", "prefix_hash": "ab12"}), "ab12")

    def test_write_logs(self):
        """Scene Builder's --slate-dir reads only slate_actionlog*/hentairim* files; any log name works here."""
        logs = [actionlog.LogFile(Path("My tags.json"), "a", ["AddTag,S,x"]),
                actionlog.LogFile(Path("other.json"), "b", ["RemoveTag,S,y"])]
        with tempfile.TemporaryDirectory() as tmp:
            folder = convert._write_logs(logs, Path(tmp, "slate"))
            files = sorted(p.name for p in folder.iterdir())
            self.assertEqual(files, ["slate_actionlog_000.json", "slate_actionlog_001.json"])
            self.assertEqual(actionlog.extract_action_log((folder / files[1]).read_text(encoding="utf-8")), ["RemoveTag,S,y"])
            self.assertIsNone(convert._write_logs([], Path(tmp, "none")))

    @staticmethod
    def _scene(scene_id, name, stages):
        """A linear scene; stages are (stage id, event, SLAL id)."""
        stage_list = [{"id": s, "positions": [{"event": [e], "slal_opts": {"event_name": n}}]} for s, e, n in stages]
        graph = {s: {"dest": [stages[i + 1][0]] if i + 1 < len(stages) else [], "x": 0.0, "y": 0.0}
                 for i, (s, _, _) in enumerate(stages)}
        return {"id": scene_id, "name": name, "stages": stage_list, "root": stages[0][0], "graph": graph}

    def _previous(self):
        """An earlier conversion that used the SLAL id as the event, as older converters did."""
        return {"pack_name": "P", "prefix_hash": "old1", "pack_author": "Author", "scenes": {
            "oldscene": self._scene("oldscene", "Doggy", [("olds0001", "Pk_Doggy_A1_S1", ""), ("olds0002", "Pk_Doggy_A1_S2", "")]),
            "oldothr1": self._scene("oldothr1", "Other", [("oldo0001", "Pk_Other_A1_S1", "")])}}

    def test_keep_ids(self):
        project = {"pack_name": "P", "prefix_hash": "new1", "pack_author": "", "scenes": {"newscene": self._scene(
            "newscene", "Doggy", [("news0001", "doggy_A1_S1", "Pk_Doggy_A1_S1"), ("news0002", "doggy_A1_S2", "PK_DOGGY_A1_S2")])}}
        self.assertEqual(convert._keep_ids(project, self._previous()), (1, 2))
        self.assertEqual((project["prefix_hash"], project["pack_author"]), ("old1", "Author"))
        scene = project["scenes"]["oldscene"]
        self.assertEqual(scene["id"], "oldscene")
        self.assertEqual([s["id"] for s in scene["stages"]], ["olds0001", "olds0002"])
        self.assertEqual((scene["root"], scene["graph"]["olds0001"]["dest"], scene["graph"]["olds0002"]["dest"]),
                         ("olds0001", ["olds0002"], []))

    def test_keep_ids_needs_the_same_scene_and_stages(self):
        project = {"pack_name": "P", "prefix_hash": "new1", "pack_author": "Mine", "scenes": {
            "newren01": self._scene("newren01", "Doggy Renamed", [("newr0001", "doggy_A1_S1", "Pk_Doggy_A1_S1")]),
            "newmore1": self._scene("newmore1", "Doggy", [("newm0001", "doggy_A1_S1", "Pk_Doggy_A1_S1"),
                                                          ("newm0002", "doggy_A1_S2", "Pk_Doggy_A1_S2"),
                                                          ("newm0003", "doggy_A1_S3", "Pk_Doggy_A1_S3")]),
            "newtwin1": self._scene("newtwin1", "Doggy", [("newt0001", "doggy_A1_S1", "Pk_Doggy_A1_S1"),
                                                          ("newt0002", "doggy_A1_S2", "Pk_Doggy_A1_S2")])}}
        self.assertEqual(convert._keep_ids(project, self._previous()), (1, 0))  # an earlier id goes to one scene only
        self.assertEqual(project["pack_author"], "Mine")
        self.assertEqual(sorted(project["scenes"]), ["newren01", "newtwin1", "oldscene"])
        more = project["scenes"]["oldscene"]  # a stage was added: the scene keeps its id, the stages theirs
        self.assertEqual(([s["id"] for s in more["stages"]], more["root"]), (["newm0001", "newm0002", "newm0003"], "newm0001"))

    def test_left_out(self):
        skip = ["Billyy (Troll) Missionary 2", "Anubs*Bear*"]
        self.assertTrue(convert.left_out("billyy (troll)  missionary 2", skip))  # case and double spaces
        self.assertTrue(convert.left_out("Anubs  Bear Test", skip))
        self.assertFalse(convert.left_out("Billyy (Troll) Missionary", skip))
        self.assertFalse(convert.left_out("Bear Anubs", skip))
        self.assertTrue(convert.left_out("Odd [name] (1)", ["Odd [name]*"]))  # only * is special
        self.assertFalse(convert.left_out("anything", []))

    def test_center_shift(self):
        self.assertEqual(placement.center_shift([0.0, 10.0]), -5.0)
        self.assertEqual(placement.center_shift([-8.0, 8.0]), -4.0)  # equal sizes: the last actor's counts
        self.assertEqual(placement.center_shift([-4.0, 0.0, 2.0]), 2.0)
        self.assertEqual(placement.center_shift([20.0]), 0.0)  # solo stages are left alone
        self.assertEqual(str(placement.center_shift([0.0, 0.0])), "0.0")

    def test_invisfurn_and_furniture_types(self):
        self.assertFalse(placement.is_invisfurn(("Billyy_Human",), "Inverted Bench Ride", ["bench"]))
        self.assertTrue(placement.is_invisfurn(("Billyy_HumanFurnitureInvis",), "Bench Sit", []))
        self.assertTrue(placement.is_invisfurn(("P",), "S", ["InvFurn"]))
        self.assertEqual(placement.furniture_types("S", ["counter", "table"]), ["TableCounter"])  # tags first
        self.assertEqual(placement.furniture_types("Bench Sit", []), ["Bench", "BenchNoble"])
        self.assertEqual(placement.furniture_types("Workbench Fun", []), ["CraftWorkbench"])
        self.assertEqual(placement.furniture_types("Sit", ["throne"]), ["Throne", "ThroneRiften", "ThroneNordic"])
        self.assertIn("Throne", placement.furniture_types("S", ["chair"]))
        self.assertIsNone(placement.furniture_types("Standing", []))

    def test_marker_offset_follows_the_furniture(self):
        self.assertEqual(placement.marker_offset(["TableCounter"]), (0.0, -22.1, 0.0, 0.0))
        self.assertEqual(placement.marker_offset(["Bench", "BenchNoble"]), (0.0, 36.0, 0.0, 180.0))
        self.assertEqual(placement.marker_offset(["Wall", "Railing"])[1], -28.5)
        self.assertIsNone(placement.marker_offset(placement.CHAIRS))  # chairs (thrones among them): none
        self.assertIsNone(placement.marker_offset(["BedRoll", "BedDouble", "BedSingle"]))
        self.assertIsNone(placement.marker_offset(["None"]))


class CoverageTests(unittest.TestCase):
    """A registry Scene Builder 3.1.2 made names its events after the .hkx files."""

    def _pack(self, root: Path, events_in_registry: list[str]) -> None:
        slal = root / "SLAnims" / "json" / "Pk.json"
        slal.parent.mkdir(parents=True)
        slal.write_text(json.dumps({"name": "Pk", "animations": [
            {"name": f"Scene {n}", "tags": "", "actors": [{"type": "female", "stages": [{"id": f"Pk_S{n}_A1_S1"}]}]}
            for n in range(4)]}))
        fnis = root / "meshes" / "actors" / "character" / "animations" / "Pk" / "FNIS_Pk_List.txt"
        fnis.parent.mkdir(parents=True)
        fnis.write_text("".join(f"b -o Pk_S{n}_A1_S1 sub\\s{n}_A1_S1.hkx AOx\n" for n in range(4)))
        registry = root / "SKSE" / "SexLab" / "Registry" / "Other.slr"
        registry.parent.mkdir(parents=True)
        registry.write_bytes(make_slr([(f"scene00{i}", f"X{i}", [(f"stage00{i}", [event], [])])
                                       for i, event in enumerate(events_in_registry)]))

    def test_a_registry_named_after_the_hkx_files_covers_the_pack(self):
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            self._pack(Path(tmp, "Data"), ["s0_A1_S1", "S1_a1_s1", "s2_A1_S1"])
            [item] = engine.scan([Path(tmp, "Data")], []).slal
            self.assertEqual((item.covered, item.covered_by), (3, {0: 3}))

    def test_a_few_shared_hkx_names_do_not(self):
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            self._pack(Path(tmp, "Data"), ["s0_A1_S1"])  # another pack's registry using one of the same file names
            [item] = engine.scan([Path(tmp, "Data")], []).slal
            self.assertEqual((item.covered, item.covered_by), (0, {}))


PLACE_SLAL = {"name": "Pack", "animations": [
    {"name": "Duo", "tags": "sex", "actors": [
        {"type": "Female", "stages": [{"id": "Duo_A1_S1"}, {"id": "Duo_A1_S2", "forward": -4}]},
        {"type": "Male", "stages": [{"id": "Duo_A2_S1", "forward": 10, "side": 1.5, "rotate": 180},
                                    {"id": "Duo_A2_S2", "forward": 2}]}]},
    {"name": "Hand Placed", "tags": "", "actors": [
        {"type": "Female", "stages": [{"id": "Hp_A1_S1"}]}, {"type": "Male", "stages": [{"id": "Hp_A2_S1", "forward": 10}]}]},
    {"name": "Table Sit", "tags": "InvisFurn,Table", "actors": [{"type": "Female", "stages": [{"id": "Ts_A1_S1"}]}]},
    {"name": "Bench Sit", "tags": "InvisFurn", "actors": [{"type": "Female", "stages": [{"id": "Bs_A1_S1"}]}]},
]}
PLACE_SLR = make_slr([
    ("scene001", "Duo", [("stage001", [("Duo_A1_S1", (0.0, 0.0, 0.0, 0.0)), ("Duo_A2_S1", (1.5, 10.0, 0.0, 180.0))], ["sex"]),
                         ("stage002", [("Duo_A1_S2", (0.0, -4.0, 0.0, 0.0)), ("Duo_A2_S2", (0.0, 2.0, 0.0, 0.0))], ["sex"])]),
    ("scene002", "Hand Placed", [("stage003", [("Hp_A1_S1", (0.0, 0.0, 0.0, 0.0)), ("Hp_A2_S1", (0.0, 7.0, 0.0, 0.0))], [])]),
    ("scene003", "Table Sit", [("stage004", ["Ts_A1_S1"], [])], placement.FURNITURE_BITS["Table"]),
    ("scene004", "Bench Sit", [("stage005", ["Bs_A1_S1"], [])]),
])


class PlacementTests(unittest.TestCase):
    def test_reads_offsets_and_furniture(self):
        f = slr.parse_slr(PLACE_SLR)
        self.assertEqual(f.scenes[0].stages[0].positions[1].offset, (1.5, 10.0, 0.0, 180.0))
        self.assertEqual(placement.furniture_names(f.scenes[2].furniture), ["Table"])
        self.assertEqual(f.scenes[3].furniture_offset, (0.0, 0.0, 0.0, 0.0))

    def test_places_only_1to1_copies_once(self):
        sources = placement.slal_positions(PLACE_SLAL)
        fixed, placed = placement.place_registry(PLACE_SLR, slr.parse_slr(PLACE_SLR), sources)
        self.assertEqual([str(p) for p in placed], ["Duo: 2 stages centered", "Table Sit: moved to its marker",
                                                    "Bench Sit: put on Bench/BenchNoble, moved to its marker"])
        out, _ = patcher.patch_slr(PLACE_SLR, {}, fixed)
        f = slr.parse_slr(out)
        self.assertEqual([[p.offset for p in st.positions] for st in f.scenes[0].stages],
                         [[(0.0, -5.0, 0.0, 0.0), (1.5, 5.0, 0.0, 180.0)], [(0.0, -2.0, 0.0, 0.0), (0.0, 4.0, 0.0, 0.0)]])
        self.assertEqual(f.scenes[1].stages[0].positions[1].offset, (0.0, 7.0, 0.0, 0.0))  # placed by hand: left alone
        self.assertEqual(f.scenes[2].furniture_offset, (0.0, -22.9, 0.0, 0.0))
        self.assertEqual(placement.furniture_names(f.scenes[3].furniture), ["Bench", "BenchNoble"])
        self.assertEqual(f.scenes[3].furniture_offset, (0.0, 36.0, 0.0, 180.0))
        self.assertEqual([s.id for s in f.scenes], [s.id for s in slr.parse_slr(PLACE_SLR).scenes])
        self.assertEqual(len(out), len(PLACE_SLR))
        self.assertEqual(placement.place_registry(out, f, sources), ({}, []))  # a second run finds nothing to do

    def test_engine_places_and_mirrors_the_project(self):
        from slsbpatcher import engine
        parsed = slr.parse_slr(PLACE_SLR)
        project = {"pack_name": "Pack", "prefix_hash": "abcd", "scenes": {
            scene.id: {"id": scene.id, "name": scene.name, "furniture": {"furni_types": ["None"], "allow_bed": False,
                                                                         "offset": {"x": 0.0, "y": 0.0, "z": 0.0, "r": 0.0}},
                       "stages": [{"id": st.id, "positions": [{"event": [p.event], "offset": dict(zip("xyzr", p.offset))}
                                                               for p in st.positions]} for st in scene.stages]}
            for scene in parsed.scenes}}
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp, "Data")
            registry = data / "SKSE" / "SexLab" / "Registry" / "Pack.slr"
            registry.parent.mkdir(parents=True)
            registry.write_bytes(PLACE_SLR)
            (registry.parent / "Pack.slsb.json").write_text(json.dumps(project), encoding="utf-8")
            slal = data / "SLAnims" / "json" / "Pack.json"
            slal.parent.mkdir(parents=True)
            slal.write_text(json.dumps(PLACE_SLAL), encoding="utf-8")
            kept = engine.execute(engine.Options(inputs=[data], out=Path(tmp, "kept"), convert=False, placement=False))
            self.assertEqual((kept.patched, kept.written), ([], 0))
            outcome = engine.execute(engine.Options(inputs=[data], out=Path(tmp, "out"), convert=False))
            [patched] = outcome.patched
            self.assertEqual(([s.name for s in patched.placed], patched.changes), (["Duo", "Table Sit", "Bench Sit"], []))
            self.assertIn("Placed 3 scenes in 1 registry the way legacy SexLab did (still the SLAL pack's own offsets): "
                          "2 stages centered, 1 scene put on its furniture, 2 scenes moved to their marker.",
                          "\n".join(outcome.summary))
            mirrored = json.loads(Path(tmp, "out", "SKSE/SexLab/Registry/Pack.slsb.json").read_text(encoding="utf-8"))
        scenes = mirrored["scenes"]
        self.assertEqual(scenes["scene001"]["stages"][0]["positions"][1]["offset"], {"x": 1.5, "y": 5.0, "z": 0.0, "r": 180.0})
        self.assertEqual(scenes["scene004"]["furniture"]["furni_types"], ["Bench", "BenchNoble"])
        self.assertEqual(scenes["scene003"]["furniture"]["offset"]["y"], -22.9)
        self.assertEqual(scenes["scene002"]["stages"][0]["positions"][1]["offset"]["y"], 7.0)


class EngineTests(unittest.TestCase):
    def test_patch_run_and_summary(self):
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp, "Data")
            registry = data / "SKSE" / "SexLab" / "Registry" / "Pack.slr"
            registry.parent.mkdir(parents=True)
            registry.write_bytes(SAMPLE)
            log = data / "SKSE" / "Plugins" / "SLATE" / "SLATE_ActionLog - Test.json"
            log.parent.mkdir(parents=True)
            log.write_text(json.dumps({"stringList": {"slate.actionlog": [
                "AddTag,Billyy Doggy,NymTag", "RemoveTag,Billyy Doggy,rough", "AddTag,Nobody Here,x"]}}))
            out = Path(tmp, "out")
            options = engine.Options(inputs=[data], out=out, convert=False)
            outcome = engine.execute(options)
            self.assertEqual(outcome.written, 1)
            [patched] = outcome.patched
            self.assertEqual((patched.added, patched.removed, patched.scenes), (1, 1, {"Billyy Doggy"}))
            self.assertEqual(outcome.unmatched, ["nobody here"])
            summary = "\n".join(outcome.summary)
            self.assertIn("Patched 1 of 1 registry: 1 tag added, 1 removed, in 1 scene.", summary)
            self.assertIn("SLATE_ActionLog - Test.json: +1 -1", summary)
            self.assertEqual(slr.parse_slr((out / "SKSE/SexLab/Registry/Pack.slr").read_bytes()).scenes[0].stages[0].tags,
                             ["billyy", "nymtag"])
            # the output is skipped as an input next time, and an untouched rerun writes nothing
            again = engine.execute(engine.Options(inputs=[data, out], out=out, convert=False, skip_logs=["SLATE_ActionLog - Test"]))
            self.assertEqual((again.written, again.patched), (0, []))


class SkipTests(unittest.TestCase):
    def test_unticked_pack_and_registry_are_left_alone(self):
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp, "Data")
            registry = data / "SKSE" / "SexLab" / "Registry" / "Pack.slr"
            registry.parent.mkdir(parents=True)
            registry.write_bytes(SAMPLE)
            slal = data / "SLAnims" / "json" / "Pack.json"
            slal.parent.mkdir(parents=True)
            slal.write_text(json.dumps({"name": "Pack", "animations": [
                {"name": "Billyy Doggy", "tags": "billyy", "actors": [
                    {"type": "female", "stages": [{"id": "B_Doggy_A1_S1"}, {"id": "B_Doggy_A1_S2"}]},
                    {"type": "male", "stages": [{"id": "B_Doggy_A2_S1"}, {"id": "B_Doggy_A2_S2"}]}]}]}))
            log = data / "SKSE" / "Plugins" / "SLATE" / "SLATE_ActionLog - Test.json"
            log.parent.mkdir(parents=True)
            log.write_text(json.dumps({"stringList": {"slate.actionlog": ["AddTag,Billyy Doggy,NymTag"]}}))
            found = engine.scan([data], [])
            self.assertEqual(found.registry_sources(), {0: [0]})

            base = dict(inputs=[data], out=Path(tmp, "out"), convert=False, dry_run=True)
            self.assertEqual(len(engine.execute(engine.Options(**base), found).patched), 1)
            skipped = engine.execute(engine.Options(**base, skip_packs=["Pack.json"]), found)
            self.assertEqual((skipped.patched, skipped.left_alone_packs, skipped.left_alone_registries),
                             ([], ["Pack.json"], ["SKSE/SexLab/Registry/Pack.slr"]))
            self.assertIn("Left alone (unticked): 1 SLAL pack, 1 registry.", "\n".join(skipped.summary))
            by_registry = engine.execute(engine.Options(**base, skip_registries=["pack.slr"]), found)
            self.assertEqual((by_registry.patched, by_registry.left_alone_registries), ([], ["SKSE/SexLab/Registry/Pack.slr"]))

    def test_left_out_animations(self):
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp, "Data")
            registry = data / "SKSE" / "SexLab" / "Registry" / "Pack.slr"
            registry.parent.mkdir(parents=True)
            registry.write_bytes(SAMPLE)  # holds Billyy Doggy only
            slal = data / "SLAnims" / "json"
            slal.mkdir(parents=True)
            stages = lambda name: [{"type": "female", "stages": [{"id": f"{name}_A1_S1"}]}]
            (slal / "Pack.json").write_text(json.dumps({"name": "Pack", "animations": [
                {"name": "Billyy Doggy", "tags": "", "actors": [{"type": "female", "stages": [{"id": "B_Doggy_A1_S1"}]}]},
                {"name": "Billyy New", "tags": "", "actors": stages("B_New")}]}))
            (slal / "Other.json").write_text(json.dumps({"name": "Other", "animations": [
                {"name": "Other One", "tags": "", "actors": stages("O_One")},
                {"name": "Other Two", "tags": "", "actors": stages("O_Two")}]}))
            found = engine.scan([data], [])
            base = dict(inputs=[data], out=Path(tmp, "out"), dry_run=True)
            plain = engine.execute(engine.Options(**base), found)
            self.assertEqual(([p.missing for p in plain.partial], plain.would_convert), ([["Billyy New"]], [("Other.json", "Data")]))
            # leaving out an animation of a pack with a registry re-converts it; a json with every animation
            # left out is not converted
            left = engine.execute(engine.Options(**base, skip_animations=["billyy new", "Other*"]), found)
            self.assertEqual((left.partial, left.would_convert, left.left_alone_packs),
                             ([], [("Pack.json", "Data")], ["Other.json"]))
            # the registry's scene "Other" is not in Pack.json: the re-conversion says it drops it
            self.assertEqual(left.reconvert_drops, [("Pack.json", "SKSE/SexLab/Registry/Pack.slr", ["Other"])])
            off = engine.execute(engine.Options(**base, convert=False, skip_animations=["billyy new"]), found)
            self.assertEqual((off.would_convert, [p.json_name for p in off.partial]), ([], []))  # converting off: patched


class Mo2Tests(unittest.TestCase):
    def test_installed_as_a_mod_and_vfs_merged_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mo2, game = root / "MO2", root / "Game Root"
            mo2.mkdir()
            (mo2 / "ModOrganizer.ini").write_text(
                "[General]\ngamePath=@ByteArray(" + str(game).replace("\\", "\\\\") + ")\n"
                "selected_profile=@ByteArray(Main)\n", encoding="utf-8")
            (mo2 / "profiles" / "Main").mkdir(parents=True)
            # modlist.txt lists the highest priority first
            (mo2 / "profiles" / "Main" / "modlist.txt").write_text(
                "+slsbPatcher Output\n+PackA\n-Disabled\n+Tools_separator\n", encoding="utf-8")
            exe = mo2 / "mods" / "slsbPatcher" / "slsbPatcher.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")

            def put(folder, rel, data=b"x"):
                path = folder / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            put(mo2 / "mods" / "PackA", "SKSE/SexLab/Registry/A.slr", b"pack")
            out = mo2 / "mods" / "slsbPatcher Output"
            put(out, "SKSE/SexLab/Registry/A.slr", b"patched")
            put(out, "SKSE/SexLab/Registry/New.slr", b"converted")
            put(out, "slsbPatcher/manifest.json", b"{}")
            # The game's Data folder as MO2's VFS shows it: every enabled mod merged, plus a real file.
            data = game / "Data"
            put(data, "SKSE/SexLab/Registry/A.slr", b"patched")
            put(data, "SKSE/SexLab/Registry/New.slr", b"converted")
            put(data, "SKSE/SexLab/Registry/Real.slr", b"real")
            put(data, "slsbPatcher/manifest.json", b"{}")

            instance = gamedata.mo2_instance_of(exe)
            self.assertEqual((instance.folder, instance.selected_profile()), (mo2, "Main"))
            self.assertIsNone(gamedata.mo2_instance_of(root))

            loaded = gamedata.load([mo2])
            self.assertEqual([layer.name for layer in loaded.layers], ["(game Data)", "PackA"])
            self.assertEqual([layer.name for layer in loaded.skipped_outputs], ["slsbPatcher Output"])
            winners = {w.rel: (w.layer.name, w.path.read_bytes()) for w in loaded.files("skse/sexlab/registry/", ".slr")}
            self.assertEqual(winners, {"SKSE/SexLab/Registry/A.slr": ("PackA", b"pack"),
                                       "SKSE/SexLab/Registry/Real.slr": ("(game Data)", b"real")})

    def test_output_into_game_data_is_never_wiped(self):
        """Started from MO2 the output folder is the game's Data folder: written into, stale files removed."""
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp, "Data")
            data.mkdir()
            (data / "Skyrim.esm").write_bytes(b"game")
            (data / "Other.esp").write_bytes(b"other mod")
            options = engine.Options(inputs=[], out=data)
            self.assertTrue(engine.out_is_usable(data))
            first = engine.Outcome(options)
            engine._write_output(options, first, {"SKSE/SexLab/Registry/A.slr": b"a", "SKSE/SexLab/Registry/B.slr": b"b"})
            engine._write_output(options, engine.Outcome(options), {"SKSE/SexLab/Registry/A.slr": b"a2"})
            self.assertEqual(sorted(p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()),
                             ["Other.esp", "SKSE/SexLab/Registry/A.slr", "Skyrim.esm", "slsbPatcher/manifest.json"])
            self.assertEqual(engine.zip_path(data), data / "slsbPatcher" / "slsbPatcher Output.zip")

    def test_output_follows_the_executable_entry(self):
        """MO2's "Create files in mod instead of overwrite" for the entry that runs the exe, else overwrite."""
        with tempfile.TemporaryDirectory() as tmp:
            mo2 = Path(tmp, "MO2")
            mo2.mkdir()
            exe = mo2 / "mods" / "slsbPatcher" / "slsbPatcher.exe"
            (mo2 / "ModOrganizer.ini").write_text(
                "[General]\nselected_profile=@ByteArray(Main)\n[customExecutables]\nsize=1\n"
                "1\\binary=" + str(exe).replace("\\", "/") + "\n1\\title=SLSB Patcher\n", encoding="utf-8")
            (mo2 / "profiles" / "Main").mkdir(parents=True)
            (mo2 / "mods" / "Out").mkdir(parents=True)
            instance = gamedata.Mo2Instance.read(mo2)
            self.assertEqual(gamedata.mo2_output_folder(instance, exe), mo2 / "overwrite")
            (mo2 / "profiles" / "Main" / "settings.ini").write_text(
                "[custom_overwrites]\nSLSB%20Patcher=Out\n", encoding="utf-8")
            self.assertEqual(gamedata.mo2_output_folder(instance, exe), mo2 / "mods" / "Out")
            self.assertEqual(gamedata.mo2_output_folder(instance, exe.with_name("slsbPatcher-cli.exe")), mo2 / "overwrite")

    def test_overwrite_away_from_modorganizer_ini(self):
        """MO2's settings can move overwrite and mods: a non-empty overwrite is still written into."""
        from unittest import mock
        from slsbpatcher import engine, install
        setups = {"base folder elsewhere": ("base_directory=ROOT/base", "base/overwrite", "base/mods"),
                  "overwrite elsewhere": ("overwrite_directory=ROOT/other/overwrite", "other/overwrite", "MO2/mods"),
                  "another name": ("overwrite_directory=%BASE_DIR%/my files", "MO2/my files", "MO2/mods")}
        for name, (setting, overwrite, mods) in setups.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                (root / "MO2").mkdir()
                (root / "MO2" / "ModOrganizer.ini").write_text(
                    "[General]\nselected_profile=@ByteArray(Main)\n[Settings]\n"
                    + setting.replace("ROOT", root.as_posix()) + "\n", encoding="utf-8")
                instance = gamedata.Mo2Instance.read(root / "MO2")
                out, mod = gamedata.mo2_output_folder(instance, root / "slsbPatcher.exe"), root / mods / "Bodies"
                self.assertEqual(out, root / overwrite)
                for folder in (out, mod):
                    folder.mkdir(parents=True)
                    (folder / "Other.esp").write_bytes(b"other")
                with mock.patch.object(install, "mo2", return_value=instance):
                    self.assertIsNone(engine.out_refusal(out))
                    options = engine.Options(inputs=[], out=out)
                    outcome = engine.Outcome(options)
                    engine._write_output(options, outcome, {"SKSE/SexLab/Registry/A.slr": b"a"})
                    self.assertIn("That is MO2's overwrite", "\n".join(engine.summarize(outcome, 1, False, 0.0)))
                    engine._write_output(options, engine.Outcome(options), {"SKSE/SexLab/Registry/B.slr": b"b"})
                    self.assertEqual(sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()),
                                     ["Other.esp", "SKSE/SexLab/Registry/B.slr", "slsbPatcher/manifest.json"])
                    self.assertIn("an empty mod in MO2", engine.out_refusal(mod))  # someone's mod stays refused
                with mock.patch.object(install, "mo2", return_value=None):
                    self.assertIsNotNone(engine.out_refusal(root))

    def test_portable_mo2_with_the_game_elsewhere(self):
        """The game in Steam's folder: MO2 is found by its library in this program; instances may share the game."""
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            mo2, other, local, game = root / "MO2", root / "Local" / "ModOrganizer" / "Skyrim", root / "Local", root / "Steam"
            for folder, content in ((other, b"other"), (mo2, b"mine")):
                (folder / "mods" / "slsbPatcher").mkdir(parents=True)
                (folder / "mods" / "slsbPatcher" / "slsbPatcher.exe").write_bytes(content)
                (folder / "profiles" / "Main").mkdir(parents=True)
                (folder / "profiles" / "Main" / "modlist.txt").write_text("+slsbPatcher\n", encoding="utf-8")
                (folder / "ModOrganizer.ini").write_text(
                    "[General]\ngamePath=@ByteArray(" + str(game).replace("\\", "\\\\") + ")\n"
                    "selected_profile=@ByteArray(Main)\n", encoding="utf-8")
            virtual = game / "Data" / "slsbPatcher.exe"
            virtual.parent.mkdir(parents=True)
            with mock.patch.dict("os.environ", LOCALAPPDATA=str(local)), \
                    mock.patch.object(gamedata, "_vfs_library", return_value=mo2 / "usvfs_x64.dll") as library:
                self.assertEqual(gamedata.real_mod_folder(virtual, virtual.parent), mo2 / "mods" / "slsbPatcher")
                self.assertEqual(gamedata.mo2_instance_of(mo2 / "mods" / "slsbPatcher").folder, mo2)
                # MO2 runs the global instance: the exe seen in Data is that instance's copy
                virtual.hardlink_to(other / "mods" / "slsbPatcher" / "slsbPatcher.exe")
                self.assertEqual(gamedata.real_mod_folder(virtual, virtual.parent), other / "mods" / "slsbPatcher")
                virtual.unlink()
                library.return_value = None
                self.assertEqual(gamedata.real_mod_folder(virtual, virtual.parent), other / "mods" / "slsbPatcher")
                (other / "ModOrganizer.ini").unlink()
                self.assertIsNone(gamedata.real_mod_folder(virtual, virtual.parent))

    def test_names_that_are_not_english(self):
        """As Qt 5.15 (MO2 2.4) and Qt 6 (MO2 2.5) write them."""
        name = 'Vidéo Патч 日本, a=b; "q" 1é2'
        for raw in (r'"Vidéo Патч 日本, a=b; \"q\" 1é2"',
                    r'"Vid\xe9o \x41f\x430\x442\x447 \x65e5\x672c, a=b; \"q\" 1\xe9\x32"'):
            self.assertEqual(gamedata._ini_value(raw), name)
        self.assertEqual(gamedata._ini_key(
            "Vid%E9o%20%U041F%U0430%U0442%U0447%20%U65E5%U672C%2C%20a%3Db%3B%20%22q%22%201%E92"), name)
        self.assertEqual(gamedata._ini_key("a%5Cb%2B%2520"), "a\\b+%20")
        self.assertEqual(gamedata._ini_value(r"back\\slash \\x41"), r"back\slash \x41")
        self.assertEqual(gamedata._ini_value(r"@ByteArray(D:\\\xd0\x98\xd0\xb3\xd1\x80\xd1\x8b\\xfer\\0a \xc3\xa9\x31)"),
                         r"D:\Игры\xfer\0a é1")
        with tempfile.TemporaryDirectory() as tmp:
            mo2 = Path(tmp).resolve()
            exe = mo2 / "mods" / "slsbPatcher" / "slsbPatcher.exe"
            (mo2 / "ModOrganizer.ini").write_text(
                "[General]\nselected_profile=@ByteArray(D\\xc3\\xa9\\x66\\x61ut)\n[customExecutables]\nsize=1\n"
                "1\\binary=" + exe.as_posix() + "\n1\\title=Патч\n", encoding="utf-8")
            (mo2 / "profiles" / "Défaut").mkdir(parents=True)
            (mo2 / "profiles" / "Défaut" / "settings.ini").write_text(
                "[custom_overwrites]\n%U041F%U0430%U0442%U0447=Sortie é\n", encoding="utf-8")
            self.assertEqual(gamedata.mo2_output_folder(gamedata.Mo2Instance.read(mo2), exe), mo2 / "mods" / "Sortie é")

    def test_never_writes_through_data_under_mo2(self):
        """A file written through MO2's Data folder that a mod already has changes that mod's copy."""
        from unittest import mock
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp, "Game Root", "Data")
            data.mkdir(parents=True)
            (data / "Skyrim.esm").write_bytes(b"game")
            options = engine.Options(inputs=[], out=data)
            with mock.patch.object(gamedata, "under_mo2_vfs", return_value=True):
                self.assertFalse(engine.out_is_usable(data))
                self.assertFalse(engine.out_is_usable(data / "slsbPatcher Output"))
                self.assertIn("Data folder", engine.out_refusal(data / "slsbPatcher Output"))
                with self.assertRaises(RuntimeError):
                    engine._write_output(options, engine.Outcome(options), {"SKSE/SexLab/Registry/A.slr": b"a"})
            self.assertEqual(sorted(p.name for p in data.iterdir()), ["Skyrim.esm"])

    def test_zaz_without_a_registry_is_reported(self):
        """ZaZ registers its scenes by script, so only an installed conversion brings them to P+."""
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            data_folder = Path(tmp, "Data")
            (data_folder / "SKSE").mkdir(parents=True)
            data = gamedata.load([data_folder])
            self.assertEqual(engine.zaz_unconverted(data, set()), "")  # no ZaZ installed
            (data_folder / "ZaZAnimationPack.esm").write_bytes(b"TES4")
            data = gamedata.load([data_folder])
            self.assertEqual(engine.zaz_unconverted(data, set()), "Data")
            self.assertEqual(engine.zaz_unconverted(data, {"Babo_ZazPillory01_A1_S1", "DDC_B_CXCross_Face_A1_S1"}), "Data")
            self.assertEqual(engine.zaz_unconverted(data, {"ZapArmbDoggy01_A1_S1"}), "")
            self.assertEqual(engine.zaz_unconverted(data, {"ZazAPPillSXEnterB"}), "")

    def test_output_mod_keeps_its_meta_ini(self):
        """An MO2 mod made for the output is written into, its meta.ini kept, stale files removed."""
        from slsbpatcher import engine
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "slsbPatcher Output")
            out.mkdir()
            (out / "meta.ini").write_text("[General]\n", encoding="utf-8")
            options = engine.Options(inputs=[], out=out)
            self.assertTrue(engine.out_is_usable(out))
            engine._write_output(options, engine.Outcome(options), {"SKSE/SexLab/Registry/A.slr": b"a",
                                                                    "meshes/x/FNIS_B_List.txt": b"b"})
            engine._write_output(options, engine.Outcome(options), {"SKSE/SexLab/Registry/A.slr": b"a2"})
            self.assertEqual(sorted(p.relative_to(out).as_posix() for p in out.rglob("*")),
                             ["SKSE", "SKSE/SexLab", "SKSE/SexLab/Registry", "SKSE/SexLab/Registry/A.slr", "meta.ini",
                              "slsbPatcher", "slsbPatcher/manifest.json"])
            self.assertFalse(engine.out_is_usable(Path(tmp)))  # holds a folder that is not an output

    def test_started_from_mo2_finds_its_real_folder(self):
        """MO2 runs an exe that lives in a mod from the virtual Data folder; its home is the mod."""
        with tempfile.TemporaryDirectory() as tmp:
            mo2 = Path(tmp, "nefaram")
            game = mo2 / "Game Root"
            mo2.mkdir()
            (mo2 / "ModOrganizer.ini").write_text(
                "[General]\ngamePath=@ByteArray(" + str(game).replace("\\", "\\\\") + ")\n"
                "selected_profile=@ByteArray(Main)\n", encoding="utf-8")
            (mo2 / "profiles" / "Main").mkdir(parents=True)
            (mo2 / "profiles" / "Main" / "modlist.txt").write_text(
                "+slsbPatcher\n+SLSB Patcher for SLP\n-[7380] slsbPatcher\n", encoding="utf-8")
            for mod in ("slsbPatcher", "SLSB Patcher for SLP", "[7380] slsbPatcher"):
                (mo2 / "mods" / mod).mkdir(parents=True)
                (mo2 / "mods" / mod / "slsbPatcher.exe").write_bytes(b"")
            (game / "Data").mkdir(parents=True)
            virtual = game / "Data" / "slsbPatcher.exe"  # where the program sees itself
            self.assertEqual(gamedata.real_mod_folder(virtual), (mo2 / "mods" / "slsbPatcher").resolve())
            self.assertEqual(gamedata.mo2_instance_of(gamedata.real_mod_folder(virtual)).folder, mo2)
            self.assertIsNone(gamedata.real_mod_folder(Path(tmp, "elsewhere", "slsbPatcher.exe")))


class GameDataTests(unittest.TestCase):
    def test_layers_and_winners(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for pack, content in (("A", b"1"), ("B", b"2")):
                p = root / "packs" / pack / "SKSE" / "SexLab" / "Registry" / "X.slr"
                p.parent.mkdir(parents=True)
                p.write_bytes(content)
            (root / "packs" / "!parked" / "SLAnims" / "json").mkdir(parents=True)
            data = gamedata.load([root / "packs"])
            self.assertEqual([layer.name for layer in data.layers], ["A", "B"])
            [winner] = data.files("skse/sexlab/registry/", ".slr")
            self.assertEqual(winner.path.read_bytes(), b"2")
            marker = root / "packs" / "B" / gamedata.OUTPUT_MARKER[0] / gamedata.OUTPUT_MARKER[1]
            marker.parent.mkdir()
            marker.write_text("{}")
            data = gamedata.load([root / "packs"])
            self.assertEqual([layer.name for layer in data.layers], ["A"])
            self.assertEqual(data.files("skse/sexlab/registry/", ".slr")[0].path.read_bytes(), b"1")


if __name__ == "__main__":
    unittest.main()
