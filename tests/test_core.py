"""Offline tests: registry format, action logs, patch rules. Run: py -m unittest discover tests"""
import json
import tempfile
import unittest
from pathlib import Path

from slsbpatcher import actionlog, convert, gamedata, patcher, placement, slr
from slsbpatcher.vendor import slsb_convert as sc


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
        self.assertEqual(logs.converter_entries[0], {"action": "addtag", "anim": "Scene One", "tag": "Leg Up"})
        self.assertEqual(len(logs.converter_entries), 4)  # 2-part lines are left out, not a crash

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
        self.assertEqual(convert._slr_stem({"pack_name": " Billyy ", "pack_version": ""}), "Billyy")
        self.assertEqual(convert._slr_stem({"pack_name": "P", "pack_version": " v1.2 beta! "}), "P_v1.2_beta")
        self.assertEqual(convert._slr_stem({"pack_name": "", "prefix_hash": "ab12"}), "ab12")

    def test_drop_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "meshes", "FNIS_X_List.txt")
            path.parent.mkdir(parents=True)
            path.write_bytes(b"b -md ab12E1 E1.hkx\r\nb -o,md,a,Tn ab12E2 E2.hkx AO\r\nb -md,a,Tn,a ab12E3 E3.hkx\r\n")
            convert._drop_md(Path(tmp))
            self.assertEqual(path.read_bytes(),
                             b"b ab12E1 E1.hkx\r\nb -o,a,Tn ab12E2 E2.hkx AO\r\nb -a,Tn ab12E3 E3.hkx\r\n")

    def test_keep_stage_ids(self):
        def scene(stage_ids, events):
            stages = [{"id": s, "positions": [{"event": [e]}]} for s, e in zip(stage_ids, events)]
            graph = {s: {"dest": [stage_ids[i + 1]] if i + 1 < len(stage_ids) else [], "x": 0, "y": 0}
                     for i, s in enumerate(stage_ids)}
            return {"id": "scene001", "name": "S", "stages": stages, "root": stage_ids[0], "graph": graph}
        old = {"pack_name": "P", "scenes": {"scene001": scene(["old00001", "old00002"], ["E1", "E2"])}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "P.slsb.json")
            path.write_text(json.dumps({"pack_name": "P", "scenes": {"scene001": scene(["new00001", "new00002"], ["E1", "E2"])}}))
            self.assertEqual(convert._keep_stage_ids(Path(tmp), {"P": old}), 2)
            kept = json.loads(path.read_text())["scenes"]["scene001"]
            self.assertEqual([s["id"] for s in kept["stages"]], ["old00001", "old00002"])
            self.assertEqual(kept["root"], "old00001")
            self.assertEqual(kept["graph"]["old00001"]["dest"], ["old00002"])

    def test_as_scene_builder_2(self):
        """Scene Builder 3's enriched import goes back to the plain SLAL read."""
        slal = {"name": "P", "animations": [{"name": "S", "tags": "Billyy, Rough,,Leg Up ", "actors": [
            {"type": "Female", "stages": [{"id": "P_S_A1_S1"}]},
            {"type": "CreatureMale", "stages": [{"id": "P_S_A2_S1"}]},
            {"type": "type", "stages": [{"id": "P_S_A3_S1"}]}]}]}
        offset = {"x": 1.0, "y": 5.0, "z": 0.0, "r": 0.0}
        stage = {"id": "st000001", "name": "S_S1", "tags": [], "extra": {"fixed_len": 9000.0, "nav_text": "", "sound": "Sucking"},
                 "positions": [{"event": ["S_A1_S1"], "anim_obj": "AOx", "offset": dict(offset), "tags": ["pVaginal"],
                                "slal_opts": {"event_name": "P_S_A1_S1", "foot_ik_disable": True, "fnis_opts": ["a", "T10"]}},
                               {"event": ["S_A2_S1"], "anim_obj": "", "offset": dict(offset), "tags": [],
                                "slal_opts": {"event_name": "P_S_A2_S1", "foot_ik_disable": False, "fnis_opts": []}},
                               {"event": ["S_A3_S1"], "anim_obj": "", "offset": dict(offset), "tags": [],
                                "slal_opts": {"event_name": "P_S_A3_S1"}}]}
        scene = {"id": "sc000001", "name": "S", "stages": [stage], "tags": ["billyy", "Dominant"], "private": True,
                 "furniture": {"furni_types": ["Table"], "allow_bed": True, "offset": dict(offset)},
                 "positions": [{"sex": {"male": False, "female": True, "futa": True}, "race": "Human", "scale": 1.1,
                                "submissive": True, "vampire": False, "dead": True},
                               {"sex": {"male": True, "female": True, "futa": False}, "race": "Wolf", "scale": 1.0,
                                "submissive": False, "vampire": False, "dead": False},
                               {"sex": {"male": False, "female": True, "futa": False}, "race": "Human", "scale": 1.0,
                                "submissive": False, "vampire": False, "dead": False}]}
        with tempfile.TemporaryDirectory() as tmp:
            json_path = Path(tmp, "P.json")
            json_path.write_text(json.dumps(slal))
            project_path = Path(tmp, "out", "P.slsb.json")
            project_path.parent.mkdir()
            project_path.write_text(json.dumps({"pack_name": "P", "anim_dir_name": "P", "hkx_dirs": {"s_a1_s1": "sub"},
                                                "scenes": {"sc000001": scene}}))
            convert._as_scene_builder_2(project_path.parent, {"p": json_path})
            project = json.loads(project_path.read_text())
        self.assertNotIn("anim_dir_name", project)
        self.assertNotIn("hkx_dirs", project)
        out = project["scenes"]["sc000001"]
        positions = out["stages"][0]["positions"]
        self.assertEqual([p["event"] for p in positions], [["P_S_A1_S1"], ["P_S_A2_S1"], ["P_S_A3_S1"]])
        self.assertEqual(positions[0], {"event": ["P_S_A1_S1"], "anim_obj": "", "tags": [],
                                        "offset": {"x": 0.0, "y": 0.0, "z": 0.0, "r": 0.0},
                                        "slal_opts": {"event_name": "P_S_A1_S1", "fnis_opts": ["a"]}})
        self.assertEqual(positions[1]["slal_opts"], {"event_name": "P_S_A2_S1"})
        self.assertEqual(out["stages"][0]["tags"], ["billyy", "rough", "leg up"])
        self.assertEqual(out["stages"][0]["extra"], {"fixed_len": 0.0, "nav_text": ""})
        self.assertEqual((out["tags"], out["private"]), ([], False))
        self.assertEqual(out["furniture"]["furni_types"], ["None"])
        self.assertEqual([p["sex"] for p in out["positions"]], [{"male": False, "female": True, "futa": False},
                                                                {"male": True, "female": False, "futa": False},
                                                                {"male": True, "female": True, "futa": True}])
        self.assertEqual((out["positions"][0]["scale"], out["positions"][0]["submissive"], out["positions"][0]["dead"]),
                         (1.0, False, False))
        self.assertEqual(out["positions"][1]["race"], "Wolf")

    def test_futa_from_the_actors_own_stage_params(self):
        """slsb-convert.py patch 5: not from StoredData.tmp_params, which carries over between scenes."""
        def flag(tags, params, pos_num=0, actor_key="a1"):
            position = {"sex": {"male": False, "female": True, "futa": False}}
            sc.ActorUtils.process_pos_flag_futa_2(tags, position, pos_num, actor_key,
                                                  {f"{actor_key}_stage_params": dict(enumerate(params))})
            return position["sex"]
        female, futa = {"male": False, "female": True, "futa": False}, {"male": False, "female": False, "futa": True}
        sc.StoredData.tmp_params.update(has_schlong="1", has_strap_on="1")  # what an earlier scene left behind
        anubs, flufy = ["futa", "anubs", "ff"], ["futa", "flufyfox"]
        self.assertEqual(flag(anubs, [{"sos": 0}, {"sos": 7}]), futa)
        self.assertEqual(flag(anubs, [{"sos": 0}, {"sos": 0}]), female)
        self.assertEqual(flag(flufy, [{"strap_on": "False"}, {"strap_on": True}]), futa)
        self.assertEqual(flag(flufy, [{"strap_on": "False"}]), female)
        self.assertEqual(flag(anubs, [{"sos": 7}], pos_num=1), female)  # another actor's slot

    def test_center_shift(self):
        self.assertEqual(placement.center_shift([0.0, 10.0]), -5.0)
        self.assertEqual(placement.center_shift([-8.0, 8.0]), -4.0)  # equal sizes: the last actor's counts
        self.assertEqual(placement.center_shift([-4.0, 0.0, 2.0]), 2.0)
        self.assertEqual(placement.center_shift([20.0]), 0.0)  # solo stages are left alone
        self.assertEqual(str(placement.center_shift([0.0, 0.0])), "0.0")

    def test_scene_builder_stem(self):
        self.assertEqual(convert._scene_builder_stem(Path("Pack.json")), "Pack")
        self.assertEqual(convert._scene_builder_stem(Path("Pack.v2.json")), "Pack")  # what its convert writes
        self.assertEqual(convert._scene_builder_stem(Path("A.b.c.json")), "A.b")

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

    def test_legacy_offsets_place_invisfurn_scenes(self):
        def animation(name, tags):
            return {"name": name, "tags": tags, "actors": [{"type": "Female", "stages": [{"id": f"{name}_A1_S1"}]}]}

        def scene(name, tags, types):
            positions = [{"event": [f"{name}_A1_S1"], "offset": {"x": 0.0, "y": 0.0, "z": 0.0, "r": 0.0}}]
            return {"name": name, "stages": [{"tags": tags, "positions": positions}],
                    "furniture": {"furni_types": types, "allow_bed": False,
                                  "offset": {"x": 0.0, "y": 0.0, "z": 0.0, "r": 0.0}}}
        slal = {"name": "P", "animations": [
            animation("Bench Sit", "Invisfurn"), animation("Table Sex", "InvFurn"),
            animation("Chair Fun", "Invisfurn,Bench"), animation("Inverted Bench", "Sex"),
        ]}
        project = {"pack_name": "P", "scenes": {
            "a": scene("Bench Sit", ["invisfurn"], ["None"]),         # the script left it on the floor
            "b": scene("Table Sex", ["invisfurn"], ["Table"]),        # the script's choice stays
            "c": scene("Chair Fun", ["invisfurn", "bench"], placement.CHAIRS),  # chair: no bench marker
            "d": scene("Inverted Bench", ["invisfurn"], ["None"]),    # the script's "inv" guess: not InvisFurn
        }}
        with tempfile.TemporaryDirectory() as tmp:
            slal_path = Path(tmp) / "P.json"
            slal_path.write_text(json.dumps(slal), encoding="utf-8")
            (Path(tmp) / "edited").mkdir()
            path = Path(tmp) / "edited" / "P.slsb.json"
            path.write_text(json.dumps(project), encoding="utf-8")
            self.assertEqual(convert._legacy_offsets(path.parent, {"p": slal_path}), (0, 1, 2))
            out = json.loads(path.read_text(encoding="utf-8"))["scenes"]
        self.assertEqual(out["a"]["furniture"]["furni_types"], ["Bench", "BenchNoble"])
        self.assertEqual(out["a"]["furniture"]["offset"], {"x": 0.0, "y": 36.0, "z": 0.0, "r": 180.0})
        self.assertEqual(out["b"]["furniture"]["furni_types"], ["Table"])
        self.assertEqual(out["b"]["furniture"]["offset"]["y"], -22.9)
        self.assertEqual(out["c"]["furniture"]["offset"]["y"], 0.0)
        self.assertEqual(out["d"]["furniture"]["furni_types"], ["None"])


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
                                                                         "offset": convert._zero()},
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
