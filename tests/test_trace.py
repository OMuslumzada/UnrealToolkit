"""uetk/trace.py without an engine: Unreal Insights' exports (hand-made here) condensed into a summary."""
import csv
import unittest

import support  # noqa: F401  (sys.path)
from support import StubProject, TempDir

from uetk import trace
from uetk.project import ToolkitError

MS = 0.001
# The game thread (id 2), times in seconds. The region is [1.000, 1.030]: the frames at 0.990 and 1.030 are only
# partly inside it, so only the two frames between count (10 ms and 20 ms).
GAME = [
    ("2", "FEngineLoop::Tick", 0.990, 1.000, 0),
    ("2", "Tick_Engine", 0.991, 0.999, 1),
    ("2", "FEngineLoop::Tick", 1.000, 1.010, 0),
    ("2", "Frame", 1.000, 1.010, 1),
    ("2", "Tick_Engine", 1.001, 1.007, 2),
    ("2", "UWorld_Tick", 1.001, 1.006, 3),
    ("2", "WaitForTasks", 1.002, 1.005, 4),
    ("2", "Slate::Tick", 1.007, 1.009, 2),
    ("2", "FEngineLoop::Tick", 1.010, 1.030, 0),
    ("2", "Frame", 1.010, 1.030, 1),
    ("2", "Tick_Engine", 1.010, 1.026, 2),
    ("2", "UWorld_Tick", 1.010, 1.024, 3),
    ("2", "UWorld_Tick", 1.011, 1.013, 4),   # inside itself: its inclusive time counts once
    ("2", "WaitForTasks", 1.013, 1.019, 4),
    ("2", "Slate::Tick", 1.026, 1.029, 2),
    ("2", "FEngineLoop::Tick", 1.030, 1.040, 0),
    ("2", "Tick_Engine", 1.031, 1.039, 1),
]
# A render thread without rendering (-nullrhi): no Frame timer, so no render track.
RENDER = [("44", "RHICmdList_Submit", 1.001, 1.002, 0), ("44", "RHICmdList_Submit", 1.011, 1.012, 0)]
# Two GPU queues: the graphics one is reported although the compute one has more events.
GPU = [
    ("65536", "Frame", 1.000, 1.009, 0), ("65536", "Lumen, \"final\" gather", 1.001, 1.008, 1),
    ("65536", "Frame", 1.010, 1.019, 0), ("65536", "Lumen, \"final\" gather", 1.011, 1.018, 1),
    ("65537", "AsyncCompute", 1.001, 1.002, 0), ("65537", "AsyncCompute", 1.003, 1.004, 0),
    ("65537", "AsyncCompute", 1.005, 1.006, 0), ("65537", "AsyncCompute", 1.011, 1.012, 0),
    ("65537", "AsyncCompute", 1.013, 1.014, 0), ("65537", "AsyncCompute", 1.015, 1.016, 0),
]
THREADS = [("2", "GameThread", ""), ("44", "RenderThread 0", "Render"), ("65536", "GPU0-Graphics0", "GPU"),
           ("65537", "GPU0-Compute0", "GPU")]
LOG = ("[2026.11.28-18.55.33:730][  7]TraceInsights: Display: Exporting timing statistics for region 'uetk' "
       "[1.000000 .. 1.030000] to 'D:/x/game_uetk.csv'\n")


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def write_events(path, rows):
    return write_csv(path, ["ThreadId", "TimerName", "StartTime", "EndTime", "Depth"],
                     [(t, n, f"{s:.6f}", f"{e:.6f}", d) for t, n, s, e, d in rows])


class ExportsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.path
        self.files = {"game": write_events(d / "game_uetk.csv", GAME),
                      "render": write_events(d / "render_uetk.csv", RENDER),
                      "gpu": write_events(d / "gpu_uetk.csv", GPU)}
        self.threads = write_csv(d / "threads.csv", ["Id", "Name", "Group"], THREADS)

    def summary(self, **kw):
        return trace.summarize_exports(self.files, self.threads, LOG, "demo", self.tmp.path / "demo.utrace", **kw)

    def test_thread_totals_inside_the_window(self):
        thread = trace.analyze(self.files["game"], (1.0, 1.03))["2"]
        self.assertEqual([round(s, 3) for _, s, _ in thread.frames], [1.0, 1.01])
        calls, incl, excl = thread.timers["UWorld_Tick"]
        self.assertEqual(calls, 3)
        self.assertAlmostEqual(incl, 19 * MS)   # 5 + 14: the nested 2 ms isn't counted again
        self.assertAlmostEqual(excl, 10 * MS)   # 2 + 6 + 2
        self.assertAlmostEqual(thread.timers["Frame"][2], 3 * MS)
        self.assertAlmostEqual(sum(t[2] for t in thread.timers.values()), 30 * MS)  # exclusive adds up to the frames

    def test_no_window_counts_every_frame(self):
        self.assertEqual(len(trace.analyze(self.files["game"])["2"].frames), 4)

    def test_summary_tracks(self):
        s = self.summary(top=3, worst=1)
        self.assertEqual(s["seconds"], 0.03)
        self.assertEqual(set(s["tracks"]), {"game", "gpu"})  # the render thread has no Frame
        game = s["tracks"]["game"]
        self.assertEqual((game["thread"], game["frame_timer"], game["frames"]), ("GameThread", "FEngineLoop::Tick", 2))
        self.assertEqual(game["frame_ms"], {"median": 10.0, "p95": 20.0, "max": 20.0})
        self.assertEqual(game["waiting_ms"], 4.5)
        self.assertEqual([(t["name"], t["excl_ms"]) for t in game["timers"][:2]], [("UWorld_Tick", 5.0),
                                                                                  ("Slate::Tick", 2.5)])
        self.assertEqual(game["timers"][0]["incl_ms"], 9.5)
        self.assertEqual(game["timers"][0]["calls"], 1.5)
        self.assertEqual(game["waits"][0]["name"], "WaitForTasks")
        self.assertEqual(s["tracks"]["gpu"]["thread"], "GPU0-Graphics0")
        self.assertEqual(s["tracks"]["gpu"]["timers"][0]["name"], 'Lumen, "final" gather')

    def test_slowest_frame(self):
        frame = self.summary(worst=1)["slowest_game_frames"][0]
        self.assertEqual((frame["ms"], frame["at_s"]), (20.0, 0.01))
        self.assertEqual([n["name"] for n in frame["chain"]],
                         ["FEngineLoop::Tick", "Frame", "Tick_Engine", "UWorld_Tick"])
        self.assertEqual(frame["children"][0], {"name": "WaitForTasks", "ms": 6.0})
        self.assertEqual(frame["excl"][0], {"name": "UWorld_Tick", "ms": 8.0})
        self.assertEqual(frame["waiting_ms"], 6.0)

    def test_no_frames_at_all(self):
        with self.assertRaises(ToolkitError):
            trace.summarize_exports({"render": self.files["render"]}, self.threads, LOG, "demo",
                                    self.tmp.path / "demo.utrace")

    def test_format_summary(self):
        text = trace.format_summary(self.summary(notes={"editor": "traced in the editor"}))
        self.assertIn("game thread (GameThread)", text)
        self.assertIn("GPU (GPU0-Graphics0)", text)
        self.assertIn("FEngineLoop::Tick 20.0 > Frame 20.0", text)
        self.assertIn("note: traced in the editor", text)
        self.assertNotIn("render thread", text)


class InsightsTest(unittest.TestCase):
    def test_export_commands_use_forward_slashes(self):
        with TempDir() as d:
            lines = trace.export_commands(d, "uetk")
        self.assertTrue(lines[0].startswith("TimingInsights.ExportThreads"))
        self.assertFalse(any("\\" in line for line in lines))
        self.assertTrue(all("-region=uetk" in line and "{region}" in line for line in lines[1:]))
        self.assertIn("-threads=GameThread ", lines[1])

    def test_whole_trace_without_a_region(self):
        with TempDir() as d:
            lines = trace.export_commands(d, "")
        self.assertFalse(any("-region" in line or "{region}" in line for line in lines))

    def test_region_bounds(self):
        self.assertEqual(trace.region_bounds(LOG), (1.0, 1.03))
        self.assertIsNone(trace.region_bounds("Exporting timing statistics for region 'other' [1 .. 2]"))


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.addCleanup(self.tmp.cleanup)
        self.project = StubProject(self.tmp.path)

    def test_resolve(self):
        path = trace.trace_path(self.project, "walk")
        path.write_bytes(b"x")
        self.assertEqual(trace.resolve(self.project, "walk"), ("walk", path))
        self.assertEqual(trace.resolve(self.project, str(path)), ("walk", path))
        with self.assertRaises(ToolkitError):
            trace.resolve(self.project, "missing")

    def test_active_file_per_instance(self):
        self.assertEqual(trace.active_file(self.project).name, "_active-editor.json")
        self.project.instance = "client1"
        self.assertEqual(trace.active_file(self.project).name, "_active-client1.json")

    def test_wait_written(self):
        path = self.tmp.path / "t.utrace"
        path.write_bytes(b"12345")
        self.assertEqual(trace.wait_written(path, timeout=5, still=0.1), 5)
        with self.assertRaises(ToolkitError):
            trace.wait_written(self.tmp.path / "never.utrace", timeout=0.3)


if __name__ == "__main__":
    unittest.main()
