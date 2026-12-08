"""uetk/config.py: ini files combined as the engine does, console variable priorities, writing, and the warnings."""
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401  (sys.path)
from support import StubProject, TempDir

from uetk import config
from uetk.project import ToolkitError


class ConfigProject(StubProject):
    """A project with a fake engine folder next to it."""

    def __init__(self, root):
        super().__init__(root / "Demo")
        self.engine_dir = root / "Engine"

    def write(self, rel, text, base=None, encoding="utf-8"):
        path = (base or self.root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
        return path

    def engine(self, rel, text):
        return self.write(rel, text, base=self.engine_dir)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.p = ConfigProject(self.tmp.path)
        users = self.tmp.path / "Users"
        patcher = mock.patch.object(config, "_user_dirs", return_value=(users / "app", users / "local", users / "doc"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        self.p.engine("Config/Base.ini", "[Core.System]\nPaths=../../../Engine/Content\n")
        self.p.engine("Config/Windows/DataDrivenPlatformInfo.ini", "[DataDrivenPlatformInfo]\nIniParent=VulkanPC\n")
        self.p.engine("Config/VulkanPC/DataDrivenPlatformInfo.ini", "; shared\n")
        self.p.engine("Config/BaseEngine.ini",
                      "[/Script/EngineSettings.GameMapsSettings]\nGameDefaultMap=/Engine/Maps/Empty\n\n"
                      "[/Script/Engine.Engine]\n+Redirects=A\n+Redirects=B\n\n"
                      "[SystemSettings]\nr.Base=1\n")
        self.p.engine("Config/BaseGame.ini", "[/Script/EngineSettings.GeneralProjectSettings]\nProjectName=Base\n")
        self.p.engine("Config/BaseScalability.ini",
                      "[ShadowQuality@0]\nr.ShadowQuality=0\n\n[ShadowQuality@3]\nr.ShadowQuality=5\n\n"
                      "[ShadowQuality@Cine]\nr.ShadowQuality=5\n")
        self.p.engine("Config/BaseDeviceProfiles.ini", "[Windows DeviceProfile]\n+CVars=r.Profiled=2\n")
        self.p.engine("Config/ConsoleVariables.ini", "[Startup]\n; r.Startup=1\n")
        self.p.write("Config/DefaultEngine.ini",
                     "[/Script/EngineSettings.GameMapsSettings]\nGameDefaultMap=/Game/Main.Main\n\n"
                     "[/Script/Engine.Engine]\n-Redirects=A\n+Redirects=C\n\n"
                     "[/Script/Engine.RendererSettings]\nr.Shadow.Virtual.Enable=1\n")

    def tearDown(self):
        pass


class ParseTest(unittest.TestCase):
    def test_lines(self):
        lines = list(enumerate(["ignored=before any section", "[S]", "; a comment", "no equals sign", " Key = v ",
                                "+Arr=a", "-Arr=b", ".Arr=c", "!Arr=ClearArray", "~Tilde=t",
                                'Quoted="  x \\"y\\" "', "[Other]", "K="], 1))
        self.assertEqual(config.parse(lines), [
            ("S", 5, "set", "Key", "v"), ("S", 6, "add_unique", "Arr", "a"), ("S", 7, "remove", "Arr", "b"),
            ("S", 8, "add", "Arr", "c"), ("S", 9, "clear", "Arr", "ClearArray"), ("S", 10, "set", "Tilde", "t"),
            ("S", 11, "set", "Quoted", '  x "y" '), ("Other", 13, "set", "K", "")])

    def test_apply(self):
        values = []
        config.apply(values, "set", "a")
        config.apply(values, "add_unique", "a")
        config.apply(values, "add", "a")
        self.assertEqual(values, ["a", "a"])
        config.apply(values, "set", "b")  # replaces the first value only
        self.assertEqual(values, ["b", "a"])
        config.apply(values, "remove", "a")
        self.assertEqual(values, ["b"])
        config.apply(values, "clear", "")
        self.assertEqual(values, [])

    def test_utf16_file(self):
        with TempDir() as tmp:
            path = tmp / "u.ini"
            path.write_bytes("[S]\r\nK=é\r\n".encode("utf-16"))
            self.assertEqual(config.parse(config.read_lines(path)), [("S", 2, "set", "K", "é")])


class ResolveTest(Base):
    def test_platform_chain(self):
        self.assertEqual(config.platform_chain(self.p.engine_dir, "Windows"), ["VulkanPC", "Windows"])

    def test_layer_order(self):
        names = [name for name, _ in config.layers(self.p, "Engine")]
        self.assertEqual(names[:4], ["AbsoluteBase", "Base", "BasePlatform", "BasePlatform"])
        self.assertLess(names.index("ProjectDefault"), names.index("EnginePlatform"))
        self.assertLess(names.index("EnginePlatform"), names.index("ProjectPlatform"))
        self.assertEqual(names[-1], "Saved")

    def test_project_overrides_engine(self):
        r = config.resolve(self.p, "Engine", "/Script/EngineSettings.GameMapsSettings", "gamedefaultmap")
        self.assertEqual(r["values"], ["/Game/Main.Main"])
        self.assertEqual([t["layer"] for t in r["trace"]], ["Base", "ProjectDefault"])
        self.assertEqual(r["trace"][1]["line"], 2)

    def test_array_commands_across_files(self):
        r = config.resolve(self.p, "Engine", "/Script/Engine.Engine", "Redirects")
        self.assertEqual(r["values"], ["B", "C"])

    def test_platform_file_and_saved_file_come_later(self):
        self.p.write("Config/Windows/WindowsEngine.ini", "[/Script/EngineSettings.GameMapsSettings]\n"
                                                         "GameDefaultMap=/Game/Win.Win\n")
        r = config.resolve(self.p, "Engine", "/Script/EngineSettings.GameMapsSettings", "GameDefaultMap")
        self.assertEqual(r["values"], ["/Game/Win.Win"])
        # The Saved file replaces the key before applying its lines, so its + doesn't keep the earlier value.
        self.p.write("Saved/Config/WindowsEditor/Engine.ini", "[/Script/Engine.Engine]\n+Redirects=Z\n")
        self.assertEqual(config.resolve(self.p, "Engine", "/Script/Engine.Engine", "Redirects")["values"], ["Z"])
        self.assertEqual(config.resolve(self.p, "Engine", "/Script/Engine.Engine", "Redirects",
                                        saved="Windows")["values"], ["B", "C"])

    def test_section_listing(self):
        keys = config.resolve_section(self.p, "Engine", "/script/engine.engine")
        self.assertEqual(keys, {"Redirects": {"values": ["B", "C"], "layer": "ProjectDefault"}})

    def test_pick_type(self):
        self.assertEqual(config.pick_type(self.p, "/Script/EngineSettings.GeneralProjectSettings"), "Game")
        self.assertEqual(config.pick_type(self.p, "Anything", "engine"), "Engine")
        with self.assertRaises(ToolkitError):
            config.pick_type(self.p, "/Script/Nowhere.Settings")
        with self.assertRaises(ToolkitError):
            config.pick_type(self.p, "X", "NoSuchType")
        self.p.write("Config/DefaultGame.ini", "[SystemSettings]\nr.X=1\n")
        with self.assertRaisesRegex(ToolkitError, "more than one"):
            config.pick_type(self.p, "SystemSettings")


class CVarTest(Base):
    def test_priorities(self):
        self.p.write("Config/DefaultScalability.ini", "[ShadowQuality@3]\nr.Shadow.Virtual.Enable=0\n")
        sources = config.cvar_sources(self.p, "r.shadow.virtual.enable")
        self.assertEqual([s["set_by"] for s in sources], ["ProjectSetting", "Scalability"])
        self.assertEqual(config.cvar_winner(sources)["section"], "/Script/Engine.RendererSettings")

    def test_scalability_only_has_no_winner(self):
        sources = config.cvar_sources(self.p, "r.ShadowQuality")
        self.assertEqual([s["section"] for s in sources], ["ShadowQuality@0", "ShadowQuality@3", "ShadowQuality@Cine"])
        self.assertIsNone(config.cvar_winner(sources))

    def test_device_profile_and_startup(self):
        self.assertEqual(config.cvar_sources(self.p, "r.Profiled")[0]["values"], ["2"])
        self.p.engine("Config/ConsoleVariables.ini", "[Startup]\nr.Base=9\n")
        sources = config.cvar_sources(self.p, "r.Base")
        self.assertEqual([s["set_by"] for s in sources], ["ConsoleVariablesIni", "SystemSettingsIni"])
        self.assertEqual(config.cvar_winner(sources)["values"], ["9"])

    def test_looks_like_cvar(self):
        self.assertTrue(config.looks_like_cvar("r.Lumen.Enable"))
        for name in ("/Script/Engine.Engine", "SystemSettings", "ShadowQuality@3"):
            self.assertFalse(config.looks_like_cvar(name))


class WriteTest(Base):
    def test_set_replaces_and_keeps_utf16_and_crlf(self):
        path = self.p.write("Config/DefaultInput.ini", "[S]\nA=1\nB=2\nA=3\n", encoding="utf-16")
        self.assertEqual(config.write(path, "s", "a", "x"), "replaced")
        raw = path.read_bytes()
        self.assertTrue(raw.startswith(b"\xff\xfe"))
        self.assertEqual(raw.decode("utf-16"), "[S]\r\nA=x\r\nB=2\r\n")

    def test_set_adds_key_and_section(self):
        path = self.p.root / "Config/DefaultEngine.ini"
        self.assertEqual(config.write(path, "/Script/Engine.RendererSettings", "r.New", "1"), "added to the section")
        self.assertEqual(config.write(path, "SystemSettings", "r.Other", " spaced "), "added a new section")
        text = path.read_bytes().decode("utf-8")
        self.assertIn("r.Shadow.Virtual.Enable=1\r\nr.New=1\r\n", text)
        self.assertTrue(text.endswith('\r\n\r\n[SystemSettings]\r\nr.Other=" spaced "\r\n'))
        self.assertEqual(config.resolve(self.p, "Engine", "SystemSettings", "r.Other")["values"], [" spaced "])

    def test_unset_drops_a_section_it_empties(self):
        path = self.p.root / "Config/DefaultEngine.ini"
        before = path.read_bytes()
        config.write(path, "SystemSettings", "r.Tmp", "1")
        self.assertEqual(config.write(path, "SystemSettings", "r.Tmp", remove=True),
                         "removed 1 line(s) and the empty section")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(config.write(path, "SystemSettings", "r.Tmp", remove=True), "nothing to remove")


class CheckTest(Base):
    def test_later_file_overrides(self):
        self.p.write("Saved/Config/WindowsEditor/Engine.ini", "[/Script/EngineSettings.GameMapsSettings]\n"
                                                              "GameDefaultMap=/Game/Saved.Saved\n")
        config.write(self.p.root / "Config/DefaultEngine.ini", "/Script/EngineSettings.GameMapsSettings",
                     "GameDefaultMap", "/Game/New.New")
        warnings = config.check(self.p, "Engine", "/Script/EngineSettings.GameMapsSettings", "GameDefaultMap",
                                "/Game/New.New")
        self.assertEqual(len(warnings), 1)
        self.assertIn("Saved/Config/WindowsEditor/Engine.ini:2", warnings[0])
        self.assertIn("editor's UI", warnings[0])

    def test_scalability_outranked_and_unknown_section(self):
        warnings = config.check(self.p, "Scalability", "ShadowQuality@3", "r.Shadow.Virtual.Enable", "0")
        self.assertTrue(any("outranks scalability" in w for w in warnings), warnings)
        warnings = config.check(self.p, "Scalability", "ShadowQualty", "r.X", "1")
        self.assertTrue(any("does nothing" in w for w in warnings), warnings)
        self.assertTrue(any("is the name right" in w for w in warnings), warnings)

    def test_engine_cvar_below_a_higher_priority(self):
        self.p.engine("Config/ConsoleVariables.ini", "[Startup]\nr.Base=9\n")
        warnings = config.check(self.p, "Engine", "SystemSettings", "r.Base", "1")
        self.assertTrue(any("ConsoleVariablesIni" in w for w in warnings), warnings)

    def test_running_editor_and_live_answers(self):
        warnings = config.check(self.p, "Engine", "SystemSettings", "r.Base", "1", editor_running=True,
                                live={"read_only": False})
        self.assertTrue(any("ue.py exec \"r.Base 1\"" in w for w in warnings), warnings)
        warnings = config.check(self.p, "Engine", "SystemSettings", "r.Base", "1", editor_running=True,
                                live={"read_only": True, "class_config": None})
        self.assertTrue(any("read-only" in w for w in warnings), warnings)
        self.assertFalse(any("ue.py exec" in w for w in warnings), warnings)
        warnings = config.check(self.p, "Engine", "/Script/EngineSettings.GeneralProjectSettings", "ProjectName", "x",
                                live={"class_config": "Game"})
        self.assertTrue(any("from Game ini files" in w for w in warnings), warnings)

    def test_nothing_to_say(self):
        self.assertEqual(config.check(self.p, "Engine", "/Script/Engine.RendererSettings", "r.Shadow.Virtual.Enable",
                                      "1"), [])


class LiveCodeTest(unittest.TestCase):
    def test_compiles(self):
        compile(config.live_code("Engine", "/Script/Engine.RendererSettings", "r.X", "r.X"), "live", "exec")
        compile(config.live_code(cvar="r.X"), "live", "exec")


if __name__ == "__main__":
    unittest.main()
