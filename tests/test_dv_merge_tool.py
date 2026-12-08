"""scripts/dv_merge_tool.py: the Diversion text merge tool (git merge-file, line endings, #include conflicts)."""
import contextlib
import importlib.util
import io
import shutil
import unittest

import support  # noqa: F401  (sys.path)
from support import ROOT, TempDir

spec = importlib.util.spec_from_file_location("dv_merge_tool", ROOT / "scripts" / "dv_merge_tool.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

BASE = b"#include \"A.h\"\n\nint Add(int a, int b)\n{\n\treturn a + b;\n}\n\nint Sub(int a, int b)\n{\n\treturn a - b;\n}\n"


def crlf(data):
    return data.replace(b"\n", b"\r\n")


@unittest.skipUnless(shutil.which("git"), "needs git on PATH")
class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.dir = self.tmp.path

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, ancestor, current, incoming):
        paths = []
        for name, data in (("ancestor", ancestor), ("current", current), ("incoming", incoming)):
            path = self.dir / f"{name}.cpp"
            path.write_bytes(data)
            paths.append(str(path))
        result = self.dir / "result.cpp"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tool.main(paths + [str(result)])
        return code, (result.read_bytes() if result.exists() else None), out.getvalue()

    def test_clean_merge(self):
        current = BASE.replace(b"return a + b;", b"return b + a;")
        incoming = BASE.replace(b"return a - b;", b"return -(b - a);")
        code, result, out = self.run_tool(BASE, current, incoming)
        self.assertEqual(code, 0)
        self.assertIn(b"return b + a;", result)
        self.assertIn(b"return -(b - a);", result)
        self.assertIn("merged", out)

    def test_crlf_against_lf_merges_and_keeps_current_endings(self):
        # Current was saved with CRLF and changed one function, incoming kept LF and changed the other: a plain
        # three-way merge sees every line changed on the current side and conflicts on the whole file.
        current = crlf(BASE.replace(b"return a + b;", b"return b + a;"))
        incoming = BASE.replace(b"return a - b;", b"return -(b - a);")
        code, result, _ = self.run_tool(BASE, current, incoming)
        self.assertEqual(code, 0)
        self.assertNotIn(b"<<<<<<<", result)
        self.assertIn(b"return b + a;\r\n", result)
        self.assertIn(b"return -(b - a);\r\n", result)
        self.assertEqual(result.count(b"\n"), result.count(b"\r\n"), "every line ends in CRLF")

    def test_lf_current_keeps_lf(self):
        current = BASE.replace(b"return a + b;", b"return b + a;")
        incoming = crlf(BASE.replace(b"return a - b;", b"return -(b - a);"))
        code, result, _ = self.run_tool(BASE, current, incoming)
        self.assertEqual(code, 0)
        self.assertNotIn(b"\r\n", result)

    def test_include_only_conflict_keeps_both(self):
        current = BASE.replace(b"#include \"A.h\"\n", b"#include \"A.h\"\n#include \"Mine.h\"\n")
        incoming = BASE.replace(b"#include \"A.h\"\n", b"#include \"A.h\"\n#include \"Theirs.h\"\n")
        code, result, _ = self.run_tool(BASE, current, incoming)
        self.assertEqual(code, 0)
        self.assertNotIn(b"<<<<<<<", result)
        self.assertLess(result.index(b"Theirs.h"), result.index(b"Mine.h"), "incoming first")
        self.assertEqual(result.count(b"#include \"A.h\""), 1)

    def test_other_conflict_keeps_markers_and_exits_1(self):
        current = BASE.replace(b"return a + b;", b"return b + a;")
        incoming = BASE.replace(b"return a + b;", b"return a + b + 0;")
        code, result, out = self.run_tool(BASE, current, incoming)
        self.assertEqual(code, 1)
        self.assertIn(b"<<<<<<< current\n", result)
        self.assertIn(b">>>>>>> incoming\n", result)
        self.assertIn("conflict", out)

    def test_include_conflict_beside_a_real_one_still_exits_1(self):
        current = BASE.replace(b"#include \"A.h\"\n", b"#include \"A.h\"\n#include \"Mine.h\"\n")
        current = current.replace(b"return a - b;", b"return b - a;")
        incoming = BASE.replace(b"#include \"A.h\"\n", b"#include \"A.h\"\n#include \"Theirs.h\"\n")
        incoming = incoming.replace(b"return a - b;", b"return a - b - 0;")
        code, result, _ = self.run_tool(BASE, current, incoming)
        self.assertEqual(code, 1)
        self.assertEqual(result.count(b"<<<<<<<"), 1, "the include hunk is resolved, the other is left")
        self.assertIn(b"Theirs.h", result)
        self.assertIn(b"Mine.h", result)

    def test_include_removed_on_one_side_is_left_alone(self):
        # Current deleted an include where incoming changed it: an empty side is not "only includes".
        base = b"#include \"A.h\"\n#include \"B.h\"\nint x;\n"
        current = b"#include \"A.h\"\nint x;\n"
        incoming = b"#include \"A.h\"\n#include \"B2.h\"\nint x;\n"
        code, result, _ = self.run_tool(base, current, incoming)
        self.assertEqual(code, 1)
        self.assertIn(b"<<<<<<<", result)

    def test_include_replaced_on_one_side_is_left_alone(self):
        # Current replaced B.h with C.h; incoming added D.h after B.h. Keeping both sides would bring B.h back.
        base = b"#include \"A.h\"\n#include \"B.h\"\nint x;\n"
        current = b"#include \"A.h\"\n#include \"C.h\"\nint x;\n"
        incoming = b"#include \"A.h\"\n#include \"B.h\"\n#include \"D.h\"\nint x;\n"
        code, result, _ = self.run_tool(base, current, incoming)
        self.assertEqual(code, 1)
        self.assertIn(b"<<<<<<<", result)

    def test_include_changed_both_ways_is_left_alone(self):
        base = b"#include \"Old.h\"\nint x;\n"
        current = b"#include \"NewA.h\"\nint x;\n"
        incoming = b"#include \"NewB.h\"\nint x;\n"
        code, result, _ = self.run_tool(base, current, incoming)
        self.assertEqual(code, 1)
        self.assertIn(b"<<<<<<<", result)

    def test_include_added_on_both_sides_appears_once(self):
        current = BASE.replace(b"#include \"A.h\"\n", b"#include \"A.h\"\n#include \"X.h\"\n#include \"Mine.h\"\n")
        incoming = BASE.replace(b"#include \"A.h\"\n", b"#include \"A.h\"\n#include \"X.h\"\n#include \"Theirs.h\"\n")
        code, result, _ = self.run_tool(BASE, current, incoming)
        self.assertEqual(code, 0)
        self.assertEqual(result.count(b"#include \"X.h\""), 1)
        self.assertIn(b"#include \"X.h\"\n#include \"Theirs.h\"\n#include \"Mine.h\"\n", result)

    def test_missing_file_exits_2_and_writes_nothing(self):
        result = self.dir / "result.cpp"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = tool.main([str(self.dir / "nope.cpp")] * 3 + [str(result)])
        self.assertEqual(code, 2)
        self.assertFalse(result.exists())

    def test_wrong_argument_count(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(tool.main(["a", "b"]), 2)


class HelpersTest(unittest.TestCase):
    def test_only_includes(self):
        self.assertTrue(tool.only_includes(b"#include \"A.h\"\n\n#include <vector>\n"))
        self.assertFalse(tool.only_includes(b"#include \"A.h\"\nint x;\n"))
        self.assertFalse(tool.only_includes(b""))
        self.assertFalse(tool.only_includes(b"\n\n"))

    def test_uses_crlf(self):
        self.assertTrue(tool.uses_crlf(b"a\r\nb\r\n"))
        self.assertFalse(tool.uses_crlf(b"a\nb\n"))
        self.assertFalse(tool.uses_crlf(b"a\r\nb\nc\nd\n"))

    def test_resolve_includes_handles_diff3_markers(self):
        merged = (b"x\n<<<<<<< current\n#include \"M.h\"\n||||||| ancestor\n=======\n#include \"T.h\"\n"
                  b">>>>>>> incoming\ny\n")
        result, left = tool.resolve_includes(merged)
        self.assertEqual(left, 0)
        self.assertEqual(result, b"x\n#include \"T.h\"\n#include \"M.h\"\ny\n")

    def test_resolve_includes_needs_the_ancestor(self):
        # Without a ||||||| section nothing says whether a side removed an include, so the hunk stays.
        merged = b"<<<<<<< current\n#include \"M.h\"\n=======\n#include \"T.h\"\n>>>>>>> incoming\n"
        self.assertEqual(tool.resolve_includes(merged), (merged, 1))


if __name__ == "__main__":
    unittest.main()
