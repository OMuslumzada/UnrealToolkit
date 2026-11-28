"""scripts/selftest.py, the parts that need no engine: the fixture files it writes, its step plan and --list."""
import ast
import contextlib
import importlib.util
import io
import re
import struct
import unittest
import wave
import zlib
from argparse import Namespace

import support  # noqa: F401  (sys.path)
from support import ROOT, TempDir

spec = importlib.util.spec_from_file_location("selftest", ROOT / "scripts" / "selftest.py")
selftest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selftest)


def read_png(path):
    """(width, height, rows of RGB bytes) of an 8-bit RGB PNG with one IDAT chunk, checking every chunk's CRC."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG signature"
    pos, chunks = 8, {}
    while pos < len(data):
        length, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        crc, = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])
        assert crc == zlib.crc32(tag + body) & 0xFFFFFFFF, f"bad CRC in {tag}"
        chunks[tag] = body
        pos += 12 + length
    width, height, depth, colour = struct.unpack(">IIBB", chunks[b"IHDR"][:10])
    assert (depth, colour) == (8, 2), "not 8-bit RGB"
    raw = zlib.decompress(chunks[b"IDAT"])
    stride = 1 + width * 3
    return width, height, [raw[y * stride + 1:(y + 1) * stride] for y in range(height)]


class FixturesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.addCleanup(self.tmp.cleanup)

    def test_png(self):
        path = self.tmp.path / "a" / "T_X.png"
        selftest.write_png(path, 3, 2, lambda x, y: (x * 10, y * 20, 7))
        width, height, rows = read_png(path)
        self.assertEqual((width, height), (3, 2))
        self.assertEqual(rows[1][6:9], bytes([20, 20, 7]))  # pixel (2, 1)

    def test_wav(self):
        path = self.tmp.path / "S_X.wav"
        selftest.write_wav(path, seconds=0.1, rate=8000)
        with wave.open(str(path), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()), (1, 2, 8000, 800))

    def test_obj_cube(self):
        path = self.tmp.path / "SM_X.obj"
        selftest.write_obj(path)
        lines = path.read_text(encoding="utf-8").splitlines()
        vertices = [l for l in lines if l.startswith("v ")]
        faces = [l for l in lines if l.startswith("f ")]
        self.assertEqual((len(vertices), len(faces)), (8, 6))
        used = {int(part.split("/")[0]) for face in faces for part in face.split()[1:]}
        self.assertEqual(used, set(range(1, 9)))

    def test_write_fixtures(self):
        run = Namespace(fixtures=self.tmp.path / "fixtures")
        selftest.write_fixtures(run)
        names = sorted(p.relative_to(run.fixtures).as_posix() for p in run.fixtures.rglob("*") if p.is_file())
        self.assertIn("import/T_SelfTest_Color.png", names)
        self.assertIn("live/T_SelfTest_Live.png", names)
        self.assertIn("specs/material.json", names)
        self.assertIn("py/spawn_game.py", names)
        for py in run.fixtures.glob("py/*.py"):
            ast.parse(py.read_text(encoding="utf-8"), str(py))  # top-level yields: the bridge wraps them


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.addCleanup(self.tmp.cleanup)
        run = Namespace(out=self.tmp.path / "out", fixtures=self.tmp.path / "fixtures", name="UETKSelfTest58",
                        version="5.8.3")
        selftest.write_fixtures(run)
        self.steps = selftest.plan(run)

    def test_stages_in_order(self):
        order = [selftest.STAGES.index(s.stage) for s in self.steps]
        self.assertEqual(order, sorted(order), "steps of a stage must not come after a later stage's")
        self.assertEqual({s.stage for s in self.steps}, set(selftest.STAGES))

    def test_names_unique_per_stage(self):
        seen = set()
        for step in self.steps:
            self.assertNotIn((step.stage, step.name), seen)
            seen.add((step.stage, step.name))

    def test_patterns_compile(self):
        for step in self.steps:
            for pattern in step.expect + step.reject:
                re.compile(pattern)

    def test_every_command_is_covered(self):
        """Each ue.py command appears in some step (bridge install/uninstall are left out: they change the user's
        environment)."""
        sys_path_ue = selftest.TOOLKIT / "ue.py"
        spec_ue = importlib.util.spec_from_file_location("ue_for_selftest", sys_path_ue)
        ue = importlib.util.module_from_spec(spec_ue)
        spec_ue.loader.exec_module(ue)
        commands = set(ue.build_parser()._subparsers._group_actions[0].choices)
        used = set()
        for step in self.steps:
            if isinstance(step.run, list):  # the first word that isn't --instance NAME
                words = [a for a in step.run if not a.startswith("-") and a not in ("server", "client1")]
                used.add(words[0])
            else:  # a function step names its command in its docstring: "..., then ue.py livecoding"
                used.update(re.findall(r"ue\.py (\w+)", step.command()))
        self.assertEqual(sorted(commands - used), [])

    def test_python_snippets_compile(self):
        for path in (self.tmp.path / "fixtures" / "py").glob("*.py"):
            ast.parse(path.read_text(encoding="utf-8"), str(path))


class ExecuteTest(unittest.TestCase):
    """Run.execute with run_step faked: which steps run and which are skipped."""

    def setUp(self):
        self.tmp = TempDir()
        self.addCleanup(self.tmp.cleanup)
        self.run = object.__new__(selftest.Run)  # no engine lookup
        self.run.project, self.run.results, self.run.broken, self.run.editor_down = self.tmp.path, [], set(), None
        self.run.args = Namespace(verbose=False)
        self.ran = []

    def execute(self, steps, outcomes):
        """outcomes: step name -> (status, output) for the steps that don't pass."""
        def run_step(step):
            self.ran.append(step.name)
            status, output = outcomes.get(step.name, ("PASS", ""))
            return {"stage": step.stage, "name": step.name, "status": status, "seconds": 0,
                    "problems": [] if status == "PASS" else ["exit code 2, expected 0"], "output": output}
        self.run.run_step = run_step
        with contextlib.redirect_stdout(io.StringIO()):
            self.run.execute(steps, {s.stage for s in steps})
        return {r["name"]: r["status"] for r in self.run.results}

    def test_editor_that_stops_answering_skips_the_editor_stages(self):
        steps = [selftest.Step(stage, name, [name]) for stage, name in
                 [("pie", "pie start"), ("pie", "wait"), ("pie", "jump"), ("close", "save"), ("net", "net start")]]
        hung = "error: Timed out after 34s. The editor never picked the request up (busy, or a modal dialog is open)"
        status = self.execute(steps, {"wait": ("FAIL", hung)})
        self.assertEqual(self.ran, ["pie start", "wait", "net start"])
        self.assertEqual(status, {"pie start": "PASS", "wait": "FAIL", "jump": "SKIP", "save": "SKIP",
                                  "net start": "PASS"})
        self.assertIn("stopped answering at pie: wait", self.run.results[2]["problems"][0])

    def test_other_failures_skip_nothing(self):
        steps = [selftest.Step("pie", name, [name]) for name in ("wait", "jump")]
        self.execute(steps, {"wait": ("FAIL", "output lacks /done after/")})
        self.assertEqual(self.ran, ["wait", "jump"])
        self.assertIsNone(self.run.editor_down)

    def test_editor_not_running_outside_the_editor_stages_is_ignored(self):
        steps = [selftest.Step("headless", "py", ["py"]), selftest.Step("editor", "info", ["info"])]
        self.execute(steps, {"py": ("FAIL", "The editor is not running. Start it with `ue.py editor start`")})
        self.assertEqual(self.ran, ["py", "info"])


class ListTest(unittest.TestCase):
    def test_list_prints_the_steps(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = selftest.main(["--list", "--stages", "setup,close"])
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("setup    info"))
        self.assertTrue(all(l.split()[0] in ("setup", "close") for l in lines))

    def test_unknown_stage(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            selftest.main(["--list", "--stages", "setup,nope"])


if __name__ == "__main__":
    unittest.main()
