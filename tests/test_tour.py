"""uetk/tour.py without an engine: the views spec, the game's command line, frame times, and a real ProfileGPU dump
(tests/fixtures/perf/tour/) condensed into a summary and compared."""
import copy
import json
import unittest
from pathlib import Path

import support  # noqa: F401  (sys.path)
from support import StubProject, TempDir

from uetk import tour
from uetk.project import ToolkitError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "perf" / "tour"


def fixture_log():
    return (FIXTURES / "game.log").read_text(encoding="utf-8")


def fixture_results():
    return json.loads((FIXTURES / "results.json").read_text(encoding="utf-8"))


class ViewsTest(unittest.TestCase):
    def test_full_and_short_views(self):
        views = tour.parse_views({"views": [
            {"name": "start"},
            {"name": "hall", "location": [100, -50.5, 120], "rotation": [-10, 90]},
            {"name": "yard.2", "location": [3000, 0, None]},
        ]})
        self.assertEqual(views[0], {"name": "start", "location": None, "rotation": None})
        self.assertEqual(views[1]["location"], [100.0, -50.5, 120.0])
        self.assertEqual(views[1]["rotation"], [-10.0, 90.0])
        self.assertIsNone(views[2]["location"][2])

    def test_default_is_the_start(self):
        self.assertEqual(tour.load_views(None), [{"name": "start", "location": None, "rotation": None}])

    def test_bad_views_say_what_is_wrong(self):
        cases = [
            ([], "non-empty list"),
            ([{"name": "a b"}], "letters, digits"),
            ([{"name": "a"}, {"name": "a"}], "already in the list"),
            ([{"name": "a", "location": [1, 2]}], "location must be [x, y, z]"),
            ([{"name": "a", "location": [1, None, 2]}], "location must be"),
            ([{"name": "a", "rotation": [1, 2, 3]}], "rotation must be [pitch, yaw]"),
            ([{"name": "a", "rotation": [True, 2]}], "rotation must be"),
            ([{"name": "a", "pos": [1, 2, 3]}], "unknown keys ['pos']"),
            (["a"], "expected an object"),
        ]
        for data, message in cases:
            with self.subTest(data=data):
                with self.assertRaises(ToolkitError) as caught:
                    tour.parse_views(data)
                self.assertIn(message, str(caught.exception))

    def test_views_file(self):
        with TempDir() as tmp:
            path = tmp / "views.json"
            path.write_text('[{"name": "hall", "location": [0, 0, null]}]', encoding="utf-8")
            self.assertEqual(tour.load_views(path)[0]["name"], "hall")
            path.write_text("[{", encoding="utf-8")
            with self.assertRaises(ToolkitError):
                tour.load_views(path)


class LaunchTest(unittest.TestCase):
    def test_spec(self):
        spec = tour.make_spec("base", [{"name": "start"}], ["r.ScreenPercentage 50"], shots=False, settle=2, seconds=None)
        self.assertEqual(spec["settle"], 2.0)
        self.assertEqual(spec["seconds"], tour.DEFAULTS["seconds"])
        self.assertEqual(spec["exec"], ["r.ScreenPercentage 50"])
        self.assertFalse(spec["shots"])

    def test_spec_refuses_what_the_command_line_would_break(self):
        with self.assertRaises(ToolkitError):
            tour.make_spec("my run", [])
        with self.assertRaises(ToolkitError) as caught:
            tour.make_spec("base", [], ["stat fps, unit"])
        self.assertIn("commas", str(caught.exception))

    def test_cmdline(self):
        with TempDir() as tmp:
            project = StubProject(tmp)
            project.editor_exe = Path("C:/Epic/UE_5.6/Engine/Binaries/Win64/UnrealEditor.exe")
            args = tour.cmdline(project, "/Game/Maps/Main", "1280x720", "base", "C:/x/game.log", ["-dx12"])
        self.assertEqual(args[1:3], [str(project.uproject), "/Game/Maps/Main"])
        for expected in ("-game", "-windowed", "-ResX=1280", "-ResY=720", "-UETKTour=base", "-abslog=C:/x/game.log"):
            self.assertIn(expected, args)
        execs = next(a for a in args if a.startswith("-ExecCmds="))
        self.assertTrue(execs.startswith("-ExecCmds=py ") and execs.endswith("editor/perf_tour.py"), execs)
        self.assertEqual(args[-1], "-dx12")

    def test_res(self):
        self.assertEqual(tour.parse_res("1920x1080"), (1920, 1080))
        with self.assertRaises(ToolkitError):
            tour.parse_res("1920*1080")

    def test_diagnose(self):
        self.assertIn("no log", tour.diagnose(""))
        self.assertIn("Python Editor Script Plugin",
                      tour.diagnose("[2026.01.01-00.00.00:000][  0]Cmd: py C:/t/perf_tour.py\nCommand not recognized: py C:/t/perf_tour.py"))
        self.assertIn("never ran", tour.diagnose("LogInit: Display: hello"))


class FrameStatsTest(unittest.TestCase):
    def test_stats(self):
        stats = tour.frame_stats([10.0] * 18 + [40.0, 12.0])
        self.assertEqual(stats["frames"], 20)
        self.assertEqual(stats["median"], 10.0)
        self.assertEqual(stats["max"], 40.0)
        self.assertEqual(stats["hitches"], 1)
        self.assertAlmostEqual(stats["avg"], 11.6)
        self.assertEqual(stats["fps"], 86.2)
        self.assertIsNone(tour.frame_stats([]))


class ProfileGpuTest(unittest.TestCase):
    def setUp(self):
        self.by_view = tour.split_by_view(fixture_log())

    def test_views_found(self):
        self.assertEqual(sorted(self.by_view), ["back", "start"])

    def test_tree(self):
        queues = tour.parse_profilegpu(self.by_view["start"][0])
        queue = tour.graphics_queue(queues)
        self.assertTrue(queue.startswith("Graphics"), queues.keys())
        graphics = queues[queue]
        self.assertGreater(graphics["frame_ms"], 0)
        passes = graphics["passes"]
        self.assertEqual((passes[0]["depth"], passes[0]["name"]), (0, "<root>"))
        root = passes[0]["inclusive_ms"]
        for before, after in zip(passes, passes[1:]):
            self.assertLessEqual(after["depth"], before["depth"] + 1, after)
        for p in passes:
            self.assertLessEqual(p["exclusive_ms"], p["inclusive_ms"] + 0.001, p)
            self.assertLessEqual(p["inclusive_ms"], root + 0.001, p)
            self.assertEqual(p["path"].split(" > ")[-1], p["name"])
            self.assertEqual(len(p["path"].split(" > ")), p["depth"] + 1)
        self.assertAlmostEqual(sum(p["exclusive_ms"] for p in passes), root, delta=root * 0.02)
        self.assertTrue(any(p["name"] == "Scene" for p in passes))

    def test_empty_queues_are_left_out(self):
        for name, queue in tour.parse_profilegpu(self.by_view["start"][0]).items():
            self.assertTrue(queue["passes"], name)

    def test_each_marker_is_a_capture(self):
        # The fixture's log has one ProfileGPU per view (an older tour); the same dump three times makes three.
        start = "\n".join(self.by_view["start"][0])
        log = "\n".join("[0]LogPython: UETK>> ProfileGPU view=start capture=%d\n%s" % (n, start) for n in (1, 2, 3))
        captures = tour.split_by_view(log)["start"]
        self.assertEqual(len(captures), 3)
        self.assertEqual(captures[0], captures[2])


def capture(frame_ms, *passes):
    """A queue of one ProfileGPU frame from (path, exclusive ms) pairs, in tree order."""
    out = []
    for path, exclusive in passes:
        names = path.split(" > ")
        out.append({"depth": len(names) - 1, "name": names[-1], "path": path, "exclusive_ms": exclusive,
                    "inclusive_ms": exclusive})
    return {"frame_ms": frame_ms, "passes": out}


class MergeCapturesTest(unittest.TestCase):
    def test_median_per_pass(self):
        merged = tour.merge_captures([
            capture(5.0, ("<root>", 0.1), ("<root> > Frame 10 > Scene", 3.0), ("<root> > Frame 10 > ClearBuffer", 1.26)),
            capture(6.0, ("<root>", 0.1), ("<root> > Frame 11 > Scene", 3.2), ("<root> > Frame 11 > ClearBuffer", 0.003)),
            capture(5.5, ("<root>", 0.1), ("<root> > Frame 12 > Scene", 2.9), ("<root> > Frame 12 > ClearBuffer", 0.004)),
        ])
        self.assertEqual(merged["captures"], 3)
        self.assertEqual(merged["frame_ms"], 5.5)
        self.assertEqual(merged["frames_ms"], [5.0, 6.0, 5.5])
        by_name = {p["name"]: p["exclusive_ms"] for p in merged["passes"]}
        self.assertEqual(by_name, {"<root>": 0.1, "Scene": 3.0, "ClearBuffer": 0.004})
        self.assertEqual(merged["passes"][1]["path"], "<root> > Frame 10 > Scene")  # named as first seen

    def test_a_pass_one_frame_missed_counts_zero_there_and_stays_under_its_parent(self):
        merged = tour.merge_captures([
            capture(5.0, ("<root>", 0.1), ("<root> > Scene", 1.0), ("<root> > Scene > Base", 2.0),
                    ("<root> > Post", 0.5)),
            capture(5.0, ("<root>", 0.1), ("<root> > Scene", 1.0), ("<root> > Scene > Base", 2.0),
                    ("<root> > Scene > CloudView", 1.45), ("<root> > Post", 0.5)),
            capture(5.0, ("<root>", 0.1), ("<root> > Scene", 1.0), ("<root> > Scene > Base", 2.0),
                    ("<root> > Post", 0.5)),
        ])
        self.assertEqual([p["path"] for p in merged["passes"]],
                         ["<root>", "<root> > Scene", "<root> > Scene > Base", "<root> > Scene > CloudView",
                          "<root> > Post"])
        self.assertEqual(merged["passes"][3]["exclusive_ms"], 0.0)

    def test_one_name_twice_under_a_parent_is_summed(self):
        merged = tour.merge_captures([capture(1.0, ("<root>", 0.0), ("<root> > Copy", 0.2), ("<root> > Copy", 0.3))])
        self.assertEqual([(p["name"], p["exclusive_ms"]) for p in merged["passes"]], [("<root>", 0.0), ("Copy", 0.5)])

    def test_one_capture_is_that_capture(self):
        queues = tour.parse_profilegpu(tour.split_by_view(fixture_log())["start"][0])
        graphics = queues[tour.graphics_queue(queues)]
        merged = tour.merge_captures([graphics])
        self.assertEqual(merged["frame_ms"], graphics["frame_ms"])
        self.assertAlmostEqual(sum(p["exclusive_ms"] for p in merged["passes"]),
                               sum(p["exclusive_ms"] for p in graphics["passes"]), places=6)


class SummaryTest(unittest.TestCase):
    def summary(self, label="base"):
        return tour.summarize(fixture_results(), fixture_log(), label, {"map": "/Game/Map", "res": "1280x720"})

    def test_summary(self):
        summary = self.summary()
        self.assertEqual(summary["kind"], "tour")
        self.assertEqual(list(summary["views"]), ["start", "back"])
        start = summary["views"]["start"]
        self.assertGreater(start["frame"]["frames"], 10)
        self.assertTrue(start["gpu"]["queue"].startswith("Graphics"))
        self.assertEqual(start["gpu"]["captures"], 1)
        self.assertEqual(summary["frames"], sum(v["frame"]["frames"] for v in summary["views"].values()))
        self.assertIn("not Shipping", summary["notes"]["build"])
        text = tour.format_summary(summary)
        self.assertIn("tour base: 2 view(s) of /Game/Map at 1280x720", text)
        self.assertIn("not Shipping", text)
        self.assertIn("back to back", text)

    def test_compare(self):
        a, b = self.summary("a"), self.summary("b")
        b = copy.deepcopy(b)
        b["views"]["start"]["frame"]["median"] *= 2
        heaviest = tour.heaviest_passes(b["views"]["start"], 1)[0]
        for p in b["views"]["start"]["gpu"]["passes"]:
            if p["path"] == heaviest["path"]:
                p["exclusive_ms"] += 1.0
        del b["views"]["back"]
        text = tour.format_compare(a, b)
        self.assertIn("+100.0%", text)
        self.assertIn("(+1.000)  " + heaviest["name"][:70], text)
        self.assertIn("only in one of them: back", text)

    def test_numbers_in_pass_names_do_not_split_them(self):
        a = {"gpu": {"passes": [{"path": "<root> > Frame 3746 (CsvFrame 411) > Scene", "exclusive_ms": 1.0}]}}
        b = {"gpu": {"passes": [{"path": "<root> > Frame 9 (CsvFrame 2) > Scene", "exclusive_ms": 1.5}]}}
        self.assertEqual([(round(x, 3), round(y, 3)) for _, x, y in tour.pass_deltas(a, b)], [(1.0, 1.5)])


if __name__ == "__main__":
    unittest.main()
