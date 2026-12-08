"""uetk/tags.py: where gameplay tags come from, name checks, and editing the tag ini files without an editor."""
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401  (sys.path)
from support import StubProject, TempDir

from uetk import config, tags
from uetk.project import ToolkitError


class TagProject(StubProject):
    def __init__(self, root):
        super().__init__(root / "Demo")
        self.engine_dir = root / "Engine"
        (self.engine_dir / "Config").mkdir(parents=True)

    def write(self, rel, text, encoding="utf-8"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
        return path

    def read(self, rel):
        return (self.root / rel).read_bytes().decode("utf-8").replace("\r\n", "\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.addCleanup(self.tmp.cleanup)
        self.p = TagProject(self.tmp.path)
        users = self.tmp.path / "Users"
        patcher = mock.patch.object(config, "_user_dirs", return_value=(users / "a", users / "b", users / "c"))
        patcher.start()
        self.addCleanup(patcher.stop)


class ParseTest(unittest.TestCase):
    def test_struct(self):
        self.assertEqual(tags.parse_struct('(Tag="A.B",DevComment="say \\"hi\\", twice")'),
                         {"Tag": "A.B", "DevComment": 'say "hi", twice'})
        self.assertEqual(tags.parse_struct("(OldTagName=A,NewTagName=B)"), {"OldTagName": "A", "NewTagName": "B"})
        self.assertIsNone(tags.parse_struct("A.B"))

    def test_entry_round_trips(self):
        line = tags.entry("A.B", 'a "quoted" \\ comment')
        self.assertEqual(tags.parse_struct(line.split("=", 1)[1]), {"Tag": "A.B", "DevComment": 'a "quoted" \\ comment'})

    def test_name_errors(self):
        for good in ("A", "Ability.Fire", "Weapon.Rifle_2"):
            self.assertIsNone(tags.name_error(good), good)
        for bad, why in (("", "empty"), (".A", "begin or end"), ("A.", "begin or end"), (" A", "begin or end"),
                         ("A,B", "','"), ('A"B', "'\"'"), ("A..B", "empty part")):
            self.assertIn(why, tags.name_error(bad), bad)
        self.assertIsNone(tags.name_error("A,B", invalid=""))


class CollectTest(Base):
    def test_sources_parents_and_redirects(self):
        self.p.write("Config/DefaultGameplayTags.ini",
                     f"[{tags.SETTINGS}]\nImportTagsFromConfig=True\n"
                     '+GameplayTagList=(Tag="Weapon.Rifle",DevComment="long gun")\n'
                     '+GameplayTagList=(Tag="Gone",DevComment="")\n-GameplayTagList=(Tag="Gone",DevComment="")\n'
                     '+GameplayTagRedirects=(OldTagName="Weapon.Gun",NewTagName="Weapon.Rifle")\n')
        self.p.write("Config/Tags/Sub/Abilities.ini", f'[{tags.LIST}]\n+GameplayTagList=(Tag="Ability.Fire",DevComment="")\n')
        self.p.write("Plugins/Kit/Config/Tags/Kit.ini", f'[{tags.LIST}]\n+GameplayTagList=(Tag="Kit.Item",DevComment="")\n')
        self.p.write("Source/Demo/Tags.cpp", 'UE_DEFINE_GAMEPLAY_TAG(TAG_Jump, "Move.Jump");\n'
                                             'UE_DEFINE_GAMEPLAY_TAG_COMMENT(TAG_Duck, "Move.Duck", "get \\"low\\"");\n')
        c = tags.collect(self.p)
        self.assertEqual(list(c["tags"]), ["Ability", "Ability.Fire", "Kit", "Kit.Item", "Move", "Move.Duck",
                                           "Move.Jump", "Weapon", "Weapon.Rifle"])
        self.assertFalse(c["tags"]["Weapon"]["explicit"])
        self.assertEqual(c["tags"]["Weapon.Rifle"]["comment"], "long gun")
        self.assertEqual(c["tags"]["Move.Duck"]["comment"], 'get "low"')
        self.assertEqual([s["kind"] for s in c["tags"]["Kit.Item"]["sources"]], ["plugin"])
        self.assertEqual(c["tags"]["Move.Jump"]["sources"][0]["line"], 1)
        self.assertEqual([(r["old"], r["new"]) for r in c["redirects"]], [("Weapon.Gun", "Weapon.Rifle")])

    def test_settings(self):
        self.p.write("Config/DefaultGameplayTags.ini", f'[{tags.SETTINGS}]\nImportTagsFromConfig=False\n'
                                                       'InvalidTagCharacters="\\"\\\',#"\n')
        s = tags.settings(self.p)
        self.assertFalse(s["import_from_config"])
        self.assertEqual(s["invalid_characters"], "\"',#")
        lines = tags.format_list(self.p, tags.collect(self.p))
        self.assertTrue(any("ImportTagsFromConfig is False" in line for line in lines))


class EditTest(Base):
    def test_add_makes_the_file_and_sorts(self):
        tags.add(self.p, "Weapon.Rifle", "long gun")
        tags.add(self.p, "Ability.Fire")
        self.assertEqual(self.p.read("Config/DefaultGameplayTags.ini"),
                         f"[{tags.SETTINGS}]\n"
                         '+GameplayTagList=(Tag="Ability.Fire",DevComment="")\n'
                         '+GameplayTagList=(Tag="Weapon.Rifle",DevComment="long gun")\n')

    def test_add_to_a_tag_source_and_refusals(self):
        path = tags.add(self.p, "Ability.Fire", source="Abilities")
        self.assertEqual(path, self.p.root / "Config/Tags/Abilities.ini")
        self.assertIn(f"[{tags.LIST}]", self.p.read("Config/Tags/Abilities.ini"))
        with self.assertRaisesRegex(ToolkitError, "already exists"):
            tags.add(self.p, "ability.fire")
        with self.assertRaisesRegex(ToolkitError, "may not contain"):
            tags.add(self.p, "A,B")
        tags.add(self.p, "Ability")  # an implicit parent can be made explicit

    def test_add_keeps_utf16(self):
        path = self.p.write("Config/DefaultGameplayTags.ini", f"[{tags.SETTINGS}]\nImportTagsFromConfig=True\n",
                            encoding="utf-16")
        tags.add(self.p, "A.B")
        self.assertTrue(path.read_bytes().startswith(b"\xff\xfe"))
        self.assertIn('Tag="A.B"', path.read_bytes().decode("utf-16"))

    def test_rename_moves_children_and_leaves_redirects(self):
        tags.add(self.p, "Weapon.Rifle", "long gun")
        tags.add(self.p, "Weapon.Rifle.Ammo")
        tags.add(self.p, "Weapon.Pistol")
        done = tags.rename(self.p, "Weapon.Rifle", "Weapon.Carbine")
        self.assertEqual([(o, n) for o, n, _ in done], [("Weapon.Rifle", "Weapon.Carbine"),
                                                        ("Weapon.Rifle.Ammo", "Weapon.Carbine.Ammo")])
        text = self.p.read("Config/DefaultGameplayTags.ini")
        self.assertIn('+GameplayTagList=(Tag="Weapon.Carbine",DevComment="long gun")', text)
        self.assertNotIn('Tag="Weapon.Rifle"', text)
        self.assertIn('+GameplayTagRedirects=(OldTagName="Weapon.Rifle.Ammo",NewTagName="Weapon.Carbine.Ammo")', text)
        c = tags.collect(self.p)
        self.assertEqual(len(c["redirects"]), 2)
        with self.assertRaisesRegex(ToolkitError, "already exists"):
            tags.rename(self.p, "Weapon.Pistol", "Weapon.Carbine")

    def test_rename_refuses_native_tags(self):
        self.p.write("Source/Demo/Tags.cpp", 'UE_DEFINE_GAMEPLAY_TAG(TAG_Jump, "Move.Jump");\n')
        with self.assertRaisesRegex(ToolkitError, "doesn't edit"):
            tags.rename(self.p, "Move.Jump", "Move.Hop")

    def test_remove_takes_redirects_to_it(self):
        tags.add(self.p, "A.B")
        tags.add(self.p, "A.C")
        tags.rename(self.p, "A.B", "A.D")
        self.assertEqual([(Path(f).name, n) for f, n in tags.remove(self.p, "a.d")], [("DefaultGameplayTags.ini", 2)])
        text = self.p.read("Config/DefaultGameplayTags.ini")
        self.assertNotIn("A.D", text)
        self.assertIn('Tag="A.C"', text)
        with self.assertRaisesRegex(ToolkitError, "parent"):
            tags.remove(self.p, "A")
        with self.assertRaisesRegex(ToolkitError, "no tag"):
            tags.remove(self.p, "Nope")


class LiveCodeTest(unittest.TestCase):
    def test_compiles(self):
        for action, kw in (("list", {}), ("usage", {"tag": "A"}), ("add", {"tag": "A", "comment": "c", "source": ""}),
                           ("rename", {"old": "A", "new": "B"}), ("remove", {"tag": "A"})):
            compile(tags.live_code(action, **kw), action, "exec")


if __name__ == "__main__":
    unittest.main()
