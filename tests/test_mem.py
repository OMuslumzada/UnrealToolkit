"""uetk/mem.py without an engine: a memory report (lines in the format UE 5.8 writes, cut down) summarized."""
import json
import unittest

import support  # noqa: F401  (sys.path)
from support import StubProject, TempDir

from uetk import mem
from uetk.project import ToolkitError

REPORT = """Changelist: 58210709
Config: Development
Device Name: WindowsEditor
Time Since Boot: 15.03 Seconds

MemReport: Begin command "Mem FromReport"
Platform Memory Stats for WindowsEditor
Process Physical Memory: 3762.97 MB used, 3962.79 MB peak
Process Virtual Memory: 8615.12 MB used, 8615.12 MB peak
Physical Memory: 13196.79 MB used,  2897.32 MB free, 16094.11 MB total
MemReport: End command "Mem FromReport"

MemReport: Begin command "obj list -resourcesizesort"
Obj List: -resourcesizesort
Objects:

        Class    Count      NumKB      MaxKB   ResExcKB  ResExcDedSysKB  ResExcDedVidKB     ResExcUnkKB
    Texture2D      160     214.49     219.49   34920.97            0.00        34916.00            4.97
        Class     9895   21207.00   21300.00       0.00            0.00            0.00            0.00
     Function    17161    9000.00    9100.00       0.00            0.00            0.00            0.00
     Material      140     478.99     479.09   13883.05        13883.05            0.00            0.00

27356 Objects (Total: 30.177M / Max: 30.371M / Res: 47.660M | ResDedSys: 13.558M / ResDedVid: 34.098M / ResUnknown: 0.005M)
MemReport: End command "obj list -resourcesizesort"

MemReport: Begin command "rhi.DumpResourceMemory"
Tracked RHIResources (2804 total with info, 9343 total tracked)
Name: Nanite.StreamingManager.ClusterPageData - Type: Buffer - Size: 528.000000000 MB - Flags: Resident | UAV | Reserved - Owner: None
Name: Shadow.Virtual.PhysicalPagePool - Type: Texture - Size: 512.000000000 MB - Flags: Resident | UAV | Reserved - Owner: None
Name: Shadow.Virtual.PhysicalPagePool - Type: Texture - Size: 512.000000000 MB - Flags: Resident | UAV | Reserved - Owner: None
Total tracked resource size: 8755.247856140 MB
    Non-Transient: 4052.440315247 MB
    Transient: 4702.807540894 MB
MemReport: End command "rhi.DumpResourceMemory"

MemReport: Begin command "rhi.dumpresourcememory summary name=Lumen"
Shown 184 entries with name Lumen. Size: 1241.34/4052.44 MB (30.63% of total non-transient)
MemReport: End command "rhi.dumpresourcememory summary name=Lumen"

MemReport: Begin command "rhi.dumpresourcememory summary name=Shadow"
Shown 61 entries with name Shadow. Size: 1285.43/4052.44 MB (31.72% of total non-transient)
MemReport: End command "rhi.dumpresourcememory summary name=Shadow"

MemReport: Begin command "rhi.dumpresourcememory summary Type=TextureCube"
Shown 0 entries with type TextureCube. Size: 0.00/4052.44 MB (0.00% of total non-transient)
MemReport: End command "rhi.dumpresourcememory summary Type=TextureCube"

MemReport: Begin command "obj list class=StaticMesh -resourcesizesort"
Obj List: class=StaticMesh -resourcesizesort
Objects:

                                                        Object     NumKB      MaxKB   ResExcKB  ResExcDedSysKB  ResExcDedVidKB     ResExcUnkKB
   StaticMesh /Engine/EditorMeshes/EditorSphere.EditorSphere      3.84       3.94     136.26           15.68            0.00          120.58
 StaticMesh /Engine/EditorMeshes/EditorShaderBall.EditorShaderBall      5.58       5.67    1710.43            6.11            0.00         1704.32

        Class    Count      NumKB      MaxKB   ResExcKB  ResExcDedSysKB  ResExcDedVidKB     ResExcUnkKB
   StaticMesh        2       9.42       9.61    1846.69           21.79            0.00         1824.90

2 Objects (Total: 0.009M / Max: 0.009M / Res: 1.803M | ResDedSys: 0.021M / ResDedVid: 0.000M / ResUnknown: 1.782M)
MemReport: End command "obj list class=StaticMesh -resourcesizesort"

MemReport: Begin command "listtextures uncompressed"
Listing uncompressed textures.
512x512 (16448 KB, 0), 512x512 (16448 KB), PF_FloatRGBA, TEXTUREGROUP_World, /Engine/MapTemplates/Sky/DaylightAmbientCubemap.DaylightAmbientCubemap, NO, NO, NO, 0, 10, YES
Total size: InMem= 16.06 MB  OnDisk= 16.06 MB  Count=1, CountApplicableToMin=0
MemReport: End command "listtextures uncompressed"

MemReport: Begin command "ListTextures"
Listing all textures.
MaxAllowedSize: Width x Height (Size in KB, Authored Bias), Current/InMem: Width x Height (Size in KB), Format, LODGroup, Name, Streaming, UnknownRef, VT, Usage Count, NumMips, Uncompressed
2048x2048 (2752 KB, 0), 2048x2048 (2752 KB), PF_DXT1, TEXTUREGROUP_Skybox, /Engine/EngineSky/T_Sky_Blue.T_Sky_Blue, YES, NO, NO, 0, 12, NO
512x512 (16448 KB, 0), 512x512 (16448 KB), PF_FloatRGBA, TEXTUREGROUP_World, /Engine/MapTemplates/Sky/DaylightAmbientCubemap.DaylightAmbientCubemap, NO, NO, NO, 0, 10, YES
2048x2048 (5462 KB, 0), 1024x1024 (1366 KB), PF_BC5, TEXTUREGROUP_Character, /Game/Characters/T_Manny_BN.T_Manny_BN, YES, NO, NO, 0, 12, NO
Total TEXTUREGROUP_World size: InMem= 16.06 MB  OnDisk= 16.06 MB
Total TEXTUREGROUP_Character size: InMem= 1.33 MB  OnDisk= 5.33 MB
Total TEXTUREGROUP_Skybox size: InMem= 2.69 MB  OnDisk= 2.69 MB
Total TEXTUREGROUP_UI size: InMem= 0.00 MB  OnDisk= 0.00 MB
Total size: InMem= 20.08 MB  OnDisk= 24.08 MB  Count=3, CountApplicableToMin=2
MemReport: End command "ListTextures"
"""


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.header, self.found = mem.sections(REPORT)

    def test_sections(self):
        self.assertEqual(self.header["Device Name"], "WindowsEditor")
        self.assertIn("rhi.DumpResourceMemory", self.found)
        self.assertEqual(mem.section(self.found, "listtextures nonvt"), [])  # not in this report
        self.assertTrue(mem.section(self.found, "LISTTEXTURES"))  # commands match without case
        self.assertEqual(mem.section(self.found, "nope", "Mem FromReport")[1], "Process Physical Memory: 3762.97 MB "
                                                                               "used, 3962.79 MB peak")

    def test_platform(self):
        m = mem.platform(mem.section(self.found, "Mem FromReport"))
        self.assertEqual(m["process_physical"], {"used": 3762.97, "peak": 3962.79})
        self.assertEqual(m["system_physical"]["total"], 16094.11)

    def test_classes(self):
        classes = mem.objects_by_class(mem.section(self.found, "obj list -resourcesizesort"))
        self.assertEqual([r["name"] for r in classes["rows"]], ["Texture2D", "Class", "Function", "Material"])
        self.assertEqual(classes["rows"][0]["count"], 160)
        self.assertEqual(classes["total"], {"objects": 27356, "mb": 30.177, "res_mb": 47.66})

    def test_objects_largest_first_without_the_class_row(self):
        meshes = mem.objects(mem.section(self.found, "obj list class=StaticMesh -resourcesizesort"))
        self.assertEqual([r["name"] for r in meshes["rows"]],
                         ["/Engine/EditorMeshes/EditorShaderBall", "/Engine/EditorMeshes/EditorSphere"])
        self.assertEqual(meshes["total"]["objects"], 2)

    def test_gpu(self):
        gpu = mem.gpu_resources(mem.section(self.found, "rhi.DumpResourceMemory"))
        self.assertEqual(len(gpu["largest"]), 3)
        self.assertAlmostEqual(gpu["resident_mb"], 4052.440315247)
        self.assertEqual(mem.gpu_categories(self.found), {"Lumen": 1241.34, "Shadow": 1285.43, "TextureCube": 0.0})

    def test_textures(self):
        tex = mem.textures(mem.section(self.found, "ListTextures"))
        first = tex["rows"][0]
        self.assertEqual((first["name"], first["size"], first["format"], first["group"], first["uncompressed"]),
                         ("/Engine/MapTemplates/Sky/DaylightAmbientCubemap", "512x512", "PF_FloatRGBA", "World", True))
        self.assertEqual(tex["rows"][-1]["size"], "1024x1024")  # in memory, not the largest allowed
        self.assertEqual(tex["total"], {"mb": 20.08, "disk_mb": 24.08, "count": 3})
        self.assertEqual(tex["groups"]["Character"], 1.33)


class SummaryTest(unittest.TestCase):
    def setUp(self):
        self.s = mem.summarize_text(REPORT, "a", "a.memreport", top=2, notes={"editor": "taken in the editor"})

    def test_summary(self):
        s = self.s
        self.assertEqual((s["device"], s["config"]), ("WindowsEditor", "Development"))
        self.assertEqual([c["name"] for c in s["objects"]["classes"]], ["Texture2D", "Class"])  # objects + resources
        self.assertEqual(s["objects"]["most_numerous"][0], {"name": "Function", "count": 17161})
        self.assertEqual(list(s["gpu"]["categories"]), ["Shadow", "Lumen"])  # largest first, zeros left out
        self.assertEqual(s["gpu"]["largest"][1], {"name": "Shadow.Virtual.PhysicalPagePool", "type": "Texture",
                                                  "mb": 512.0, "count": 2})
        self.assertEqual(s["textures"]["uncompressed"]["count"], 1)
        self.assertNotIn("UI", s["textures"]["groups"])
        self.assertEqual(s["static_meshes"]["largest"][0]["name"], "/Engine/EditorMeshes/EditorShaderBall")
        self.assertNotIn("skeletal_meshes", s)  # no such section in this report

    def test_format(self):
        text = mem.format_summary(self.s)
        self.assertIn("process: 3763 MB physical (peak 3963)", text)
        self.assertIn("Shadow.Virtual.PhysicalPagePool 512 x2", text)
        self.assertIn("uncompressed: 1 textures", text)
        self.assertIn("note: taken in the editor", text)

    def test_compare(self):
        b = json.loads(json.dumps(self.s))
        b["label"] = "b"
        b["gpu"]["resident_mb"] = self.s["gpu"]["resident_mb"] / 2
        text = mem.format_compare(self.s, b)
        self.assertRegex(text, r"GPU resident\s+4052\.4\s+2026\.2\s+-2026\.2\s+-50\.0%")

    def test_not_a_report(self):
        with self.assertRaises(ToolkitError):
            mem.summarize_text("just a log\n", "x", "x.memreport")


class FilesTest(unittest.TestCase):
    def test_summarize_keeps_a_copy(self):
        with TempDir() as d:
            project = StubProject(d)
            source = d / "Pid1_Map.memreport"
            source.write_text(REPORT, encoding="utf-8")
            mem.summarize(project, source, "walk")
            self.assertTrue((mem.out_dir(project) / "walk.memreport").is_file())
            self.assertEqual(mem.load(project, "walk")["label"], "walk")
            self.assertEqual(mem.resolve(project, "walk")[0], "walk")
            mem.summarize(project, mem.out_dir(project) / "walk.memreport", "walk")  # summarizing it in place
            with self.assertRaises(ToolkitError):
                mem.resolve(project, "nope")


if __name__ == "__main__":
    unittest.main()
