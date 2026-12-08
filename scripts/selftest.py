"""Self-test: run ue.py's commands against a project made from an engine template, and report what passed.

    python scripts/selftest.py                          # UE 5.8, First Person template, in <temp>/uetk-selftest
    python scripts/selftest.py --stages setup,headless  # only some stages
    python scripts/selftest.py --list                   # print the steps without running anything
    python scripts/selftest.py --engine 5.8 --work D:/Temp/uetk-selftest --package

Run it before a release (TODO.md, section 3). The first run makes the project with scripts/new_from_template.py;
later runs reuse it (--fresh makes a new one). It then drives the project through ue.py as a user would:

    setup     info, snapshots, plugins install, genproject, build
    headless  py, import, validate, bpdump and test in a headless editor
    editor    a windowed editor: materials, input, Blueprints, widgets, VFX, renders, validate, bpdump, import,
              a trace, Live Coding, build --restart
    pie       Play-In-Editor: forced keys and mouse, input contexts, a menu driven with `ui`, spawning, perf, trace, mem
    close     save, editor stop, kill
    net       a `ue.py net` listen server and client, scripts/net_smoke_test.py, a trace and a memreport of the
              server
    package   BuildCookRun of a Development build (only with --package; slow)

Each step checks the exit code, the output and the files it should write. A step whose failure makes the rest of its
stage meaningless (a build, the editor start) skips that stage and the stages that need it. When the editor stops
answering or exits (a GPU crash, say), the rest of the editor, pie and close stages is skipped. The report goes to
<work>/reports/; the exit code is 0 when every step that ran passed.

The content it makes lives in /Game/SelfTest and /Game/SelfTestHeadless, which each run deletes before it starts
(with no editor of the project running). Outside the work folder it touches only the shared derived data cache and,
while its editor runs, the editor's background throttling (`editor start --no-throttle`, put back by `editor stop`).
"""
import argparse
import json
import math
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Union

SCRIPTS = Path(__file__).resolve().parent
TOOLKIT = SCRIPTS.parent
if (TOOLKIT / "ue.py").exists():  # a clone; installed, scripts/ is uetk/_scripts and ue is a top-level module
    sys.path.insert(0, str(TOOLKIT))
    UE_CMD = [sys.executable, str(TOOLKIT / "ue.py")]
else:
    UE_CMD = [sys.executable, "-m", "ue"]

from uetk import __version__  # noqa: E402
from uetk.project import _engine_from_launcher_manifest, _engine_from_registry  # noqa: E402

STAGES = ["setup", "headless", "editor", "pie", "close", "net", "package"]
DEFAULT_STAGES = [s for s in STAGES if s != "package"]
# A stage is skipped when a stage it needs ran in this run and a gate step of it failed.
NEEDS = {"headless": ["setup"], "editor": ["setup"], "pie": ["setup"], "close": ["editor"], "net": ["setup"],
         "package": ["setup"]}
# The stages that drive the windowed editor. Once a step of one fails because the editor stopped answering or exited
# (a GPU crash, a modal dialog), the rest of them is skipped: each step would wait out its timeout, minutes each.
EDITOR_STAGES = ("editor", "pie", "close")
EDITOR_DOWN = re.compile(r"The editor never picked the request up|The editor process exited while the request was "
                         r"pending|The editor is not running")

ROOT = "/Game/SelfTest"
HEADLESS_ROOT = "/Game/SelfTestHeadless"
LEVEL = f"{ROOT}/Lvl_SelfTest"
MAT, MAT_INST = f"{ROOT}/M_SelfTest", f"{ROOT}/MI_SelfTest"
MAT_OLD, MAT_OLD_INST = f"{ROOT}/M_SelfTestOld", f"{ROOT}/MI_SelfTestOld"
BP = f"{ROOT}/BP_SelfTest"
WBP = f"{ROOT}/WBP_SelfTest"
VFX = f"{ROOT}/NS_SelfTest"
IMC, IA = f"{ROOT}/Input/IMC_SelfTest", f"{ROOT}/Input/IA_SelfTest"
TEMPLATE_LEVEL = "/Game/FirstPerson/Lvl_FirstPerson"
TEMPLATE_PC = "/Game/FirstPerson/Blueprints/BP_FirstPersonPlayerController"

TEST_CPP = """// Written by UnrealToolkit's scripts/selftest.py on every run.
// `ue.py test` runs it; `ue.py livecoding` patches it.
#include "Misc/AutomationTest.h"

#if WITH_DEV_AUTOMATION_TESTS

IMPLEMENT_SIMPLE_AUTOMATION_TEST(FUETKSelfTestArithmetic, "UETKSelfTest.Arithmetic",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FUETKSelfTestArithmetic::RunTest(const FString& Parameters)
{
	const int32 Expected = 4;
	TestEqual(TEXT("2 + 2"), 2 + 2, Expected);
	// selftest: livecoding
	return true;
}

#endif
"""
LIVE_CODING_EDIT = ("// selftest: livecoding", 'TestTrue(TEXT("patched by Live Coding"), Expected > 3);')


# --------------------------------------------------------------------------------------------------- steps

@dataclass
class Step:
    """One check. run: ue.py arguments, or a function(run) that returns its output and raises to fail."""
    stage: str
    name: str
    run: Union[list, Callable]
    expect: tuple = ()       # regexes the output must match
    reject: tuple = ()       # regexes it must not match
    files: tuple = ()        # files it must write (non-empty); deleted before the step
    code: int = 0            # expected exit code
    timeout: float = 600
    gate: bool = False       # on failure, skip the rest of the stage (and the stages that need it)
    needs: tuple = ()        # project-relative files that must exist, else the step is skipped
    check: Optional[Callable] = None  # function(run) -> a problem (str) or None, after the step

    def command(self):
        return "ue.py " + subprocess.list2cmdline(self.run) if isinstance(self.run, list) else self.run.__doc__ or ""


def plan(r):
    """Every step, in order. r is the Run (paths)."""
    out, fx = r.out, r.fixtures
    steps = []

    def add(stage, name, run, **kw):
        steps.append(Step(stage, name, run, **kw))

    def py(code, name):
        """ue.py py arguments for a snippet: multi-line code goes through a file (-f)."""
        if "\n" not in code:
            return ["py", code]
        path = fx / "py" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code.strip() + "\n", encoding="utf-8")
        return ["py", "-f", str(path)]

    png = lambda name: out / f"{name}.png"  # noqa: E731

    # -- setup: no editor -----------------------------------------------------------------------------
    s = "setup"
    add(s, "info", ["info"], expect=(rf"Engine\s*: {re.escape(r.version)}", r"Targets : .*Editor"))
    add(s, "crash", ["crash"])
    add(s, "bridge status", ["bridge", "status"], expect=(r"^state: ",))
    add(s, "vfx presets", ["vfx", "presets"], expect=(r"^sparks ", r"^fire "))
    add(s, "snapshot save", ["snapshot", "save", "Saved/SelfTestState", "--name", "selftest"], expect=(r"^Saved ",))
    add(s, "snapshot status", _change_snapshot_files, check=_snapshot_status)
    add(s, "snapshot restore", ["snapshot", "restore", "--name", "selftest"], expect=(r"^Restored ",),
        check=_snapshot_restored)
    add(s, "config list", ["config", "list"], expect=(r"^\s+\* ProjectDefault\s+Config/DefaultEngine\.ini",))
    add(s, "config get", ["config", "get", "/Script/EngineSettings.GameMapsSettings", "GameDefaultMap"],
        expect=(r"^\s+= /Game/", r"ProjectDefault\s+GameDefaultMap="))
    add(s, "config set", ["config", "set", "SystemSettings", "r.SelfTest.Config", "1"],
        expect=(r"Config/DefaultEngine\.ini: \[SystemSettings\] r\.SelfTest\.Config=1", r"resolves to: 1$"))
    add(s, "config get (cvar)", ["config", "get", "r.SelfTest.Config"],
        expect=(r"= 1\s+from Engine \[SystemSettings\] \(SystemSettingsIni\)",))
    add(s, "config unset", ["config", "unset", "r.SelfTest.Config"], expect=(r"removed 1 line",),
        check=_config_clean)
    add(s, "tags add", ["tags", "add", "SelfTest.Tag.A", "--comment", "selftest"],
        expect=(r"Config/DefaultGameplayTags\.ini: added SelfTest\.Tag\.A",))
    add(s, "tags list", ["tags", "list", "SelfTest"],
        expect=(r"SelfTest\.Tag\.A\s+Config/DefaultGameplayTags\.ini:\d+\s+# selftest", r"\(implicit: a parent\)"))
    add(s, "tags rename", ["tags", "rename", "SelfTest.Tag.A", "SelfTest.Tag.B"],
        expect=(r"SelfTest\.Tag\.A -> SelfTest\.Tag\.B, with a redirect",))
    add(s, "tags remove", ["tags", "remove", "SelfTest.Tag.B", "--no-check"], expect=(r"removed 2 line",),
        check=_tags_clean)
    add(s, "plugins install", ["plugins", "install"])
    add(s, "plugins status", ["plugins", "status"], expect=(r"^UETKEditor\s+(installed|built)", r"^UETKVfx\s+"))
    add(s, "genproject", ["genproject"], timeout=900)
    add(s, "build", ["build"], timeout=3600, gate=True)
    add(s, "plugins built", ["plugins", "status"], expect=(r"^UETKEditor\s+built", r"^UETKVfx\s+built"))

    # -- headless: UnrealEditor-Cmd, no editor window -------------------------------------------------
    s = "headless"
    add(s, "py --headless", ["py", "--headless", "unreal.SystemLibrary.get_engine_version()"],
        expect=(rf"^{re.escape(r.version)}",), timeout=1800, gate=True)
    add(s, "import (folder)", ["import", str(fx / "import"), "--to", HEADLESS_ROOT], timeout=1800,
        expect=(r"T_SelfTest_Color\.png", r"T_SelfTest_N\.png", r"S_SelfTest\.wav", r"SM_SelfTest\.obj",
                r", 0 error\(s\)"))
    add(s, "import --status", ["import", "--status", HEADLESS_ROOT], timeout=1800,
        expect=(r"^unchanged ", r"imported assets: \d+ unchanged$"), reject=(r"^changed ", r"^missing "))
    add(s, "validate", ["validate", HEADLESS_ROOT], timeout=1800, expect=(r"^ok: 0 error",))
    add(s, "bpdump", ["bpdump", "--headless", "--out", str(out / "bpdump-headless")], timeout=1800,
        expect=(r"\d+ Blueprints, [1-9]\d* level Blueprints",))  # TP_FirstPerson's Lvl_Shooter has one
    add(s, "test", ["test"], timeout=1800, expect=(r"\[Success\] UETKSelfTest\.Arithmetic", r"^1 passed"))

    # -- editor: a windowed editor ----------------------------------------------------------------------
    s = "editor"
    add(s, "editor start --no-wait", ["editor", "start", "--no-wait", "--no-throttle"], timeout=1800,
        expect=(r"Launched editor|already running",), gate=True)
    add(s, "editor wait", ["editor", "wait", "--timeout", "3600"], timeout=3700, expect=(r"Editor ready",),
        gate=True)
    add(s, "editor status", ["editor", "status"], expect=(r"bridge: ok", r'"ready": true'))
    add(s, "info", ["info"], expect=(r"Bridge  : ok",))
    add(s, "windows", ["windows"], expect=(r"^editor pid \d+",))
    add(s, "screenshot", ["screenshot", "--out", str(png("editor-window"))], files=(png("editor-window"),))
    add(s, "py", ["py", "1 + 1"], expect=(r"^2$",))
    add(s, "py scenario", py("yield ueh.frames(2)\n'two frames later'", "frames"), expect=(r"two frames later",))
    add(s, "exec", ["exec", "r.VSync 0"])
    add(s, "wait", ["wait", "ueh.level() is not None", "--timeout", "30"], expect=(r"done after",))
    add(s, "log", ["log", "--tail", "5"], expect=(r"^# ",))
    add(s, "log --errors", ["log", "--errors", "--tail", "5"], expect=(r"^# ",))
    add(s, "plugins loaded", ["plugins", "status"], expect=(r"^UETKEditor .*, loaded", r"^UETKVfx .*, loaded"))
    add(s, "new level", py(f"""
les = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
assert les.new_level({LEVEL!r}, False), 'new_level failed'
ueh.spawn('/Script/Engine.DirectionalLight', (0, 0, 600), rotation=(-50, 30, 0), label='SelfTestSun')
ueh.spawn('/Script/Engine.StaticMeshActor', (0, 0, -10), label='SelfTestFloor', scale=(20, 20, 0.2))
floor = ueh.actor('SelfTestFloor')  # spawn returns a summary
floor.static_mesh_component.set_static_mesh(unreal.load_asset('/Engine/BasicShapes/Cube'))
ueh.save_level()
ueh.level()
""", "new_level"), expect=(re.escape(LEVEL),), gate=True)

    add(s, "mat nodes", ["mat", "nodes", "noise"], expect=(r"Noise",))
    add(s, "mat create", ["mat", "create", MAT, "--spec", str(fx / "specs" / "material.json")],
        expect=(r'"ok": true',))
    add(s, "mat describe", ["mat", "describe", MAT], expect=(r"Tint", r"Roughness", r"base_color"))
    add(s, "mat compile", ["mat", "compile", MAT], expect=(r'"errors": \[\]', r'"finished": true'))
    add(s, "mat instance", ["mat", "instance", MAT_INST, "--parent", MAT, "--set", "Roughness=0.2",
                            "Tint=[0.1,0.4,1,1]"])
    add(s, "mat params", ["mat", "params", MAT_INST], expect=(r"Roughness", r"0\.2"))
    add(s, "mat preview", ["mat", "preview", MAT_INST, "--out", str(png("mat-preview"))],
        files=(png("mat-preview"),))

    add(s, "input create", ["input", "create", "--spec", str(fx / "specs" / "input.json")])
    add(s, "input dump (context)", ["input", "dump", IMC], expect=(r"IA_SelfTest", r"\bK\b"))
    add(s, "input map", ["input", "map", IMC, "IA_SelfTest", "L", "--trigger", "hold"])
    add(s, "input dump (mapped)", ["input", "dump", IMC], expect=(r"\bL\b", r"(?i)hold"))
    add(s, "input unmap", ["input", "unmap", IMC, "--key", "L"])
    add(s, "input dump (unmapped)", ["input", "dump", IMC], expect=(r"\bK\b",), reject=(r"\bL\b",))
    add(s, "input dump (project)", ["input", "dump"], expect=(r"IMC_Default", r"IMC_SelfTest"))
    add(s, "input keys", ["input", "keys", "gamepad"], expect=(r"Gamepad_FaceButton_Bottom",))
    add(s, "input use", ["input", "use", TEMPLATE_PC, IMC, "--no-save"])
    add(s, "input use --remove", ["input", "use", TEMPLATE_PC, IMC, "--remove", "--no-save"])

    add(s, "Blueprint from bpedit", py(f"""
bp = {BP!r}
ueh.create_bp('Actor', bp)
bpedit.add_variable(bp, 'Health', 'float', 100, editable=True, expose_on_spawn=True)
g = bpedit.graph(bp)
g.chain(g.event('BeginPlay'), g.call('PrintString', InString='uetk-selftest BeginPlay'))
result = bpedit.compile(bp)
ueh.set(bp, 'bReplicates', True)
ueh.save(bp)
result['status']
""", "make_bp"), expect=(r"^ok$",))
    add(s, "bp graphs", ["bp", "graphs", BP], expect=(r"EventGraph",))
    add(s, "bp graph", ["bp", "graph", BP], expect=(r"PrintString|Print String", r"BeginPlay"))
    add(s, "bp compile", ["bp", "compile", BP], expect=(r'"status": "ok"',))

    add(s, "ui create", ["ui", "create", WBP, "--spec", str(fx / "specs" / "widget.json")])
    add(s, "ui wiring (bpedit)", py(f"""
wbp = {WBP!r}
g = bpedit.graph(wbp)
clicked = g.bound_event('PressMeButton', 'OnClicked')
set_text = g.call('SetText', cls='TextBlock', InText='Pressed')
g.link(g.get('Title'), 'Title', set_text, 'self')
g.chain(clicked, set_text)
result = bpedit.compile(wbp)
ueh.save(wbp)
result['status']
""", "wire_widget"), expect=(r"^ok$",))
    add(s, "ui describe", ["ui", "describe", WBP], expect=(r"PressMeButton", r"NameField", r"VolumeSlider"))

    add(s, "vfx status", ["vfx", "status"], expect=(r"^UETKVfx .*loaded",))
    add(s, "vfx create", ["vfx", "create", VFX, "--preset", "sparks"], timeout=900)
    add(s, "vfx describe", ["vfx", "describe", VFX], expect=(r"(?i)emitter|spawn",))
    add(s, "vfx preview", ["vfx", "preview", VFX, "--out", str(png("vfx-preview"))], timeout=900,
        files=(png("vfx-preview"),))
    add(s, "vfx modules", ["vfx", "modules", "noise"], expect=(r"(?i)noise",))
    add(s, "vfx place", ["vfx", "place", VFX, "--at", "0,0,200", "--label", "SelfTestVfx"])

    add(s, "spawn in the level", py(f"""
ueh.spawn('/Script/Engine.StaticMeshActor', (0, 0, 100), label='SelfTestCube')
cube = ueh.actor('SelfTestCube')
cube.static_mesh_component.set_static_mesh(unreal.load_asset('/Engine/BasicShapes/Cube'))
cube.static_mesh_component.set_material(0, unreal.load_asset({MAT_INST!r}))
cube.get_actor_label()
""", "spawn_cube"), expect=(r"SelfTestCube",))
    add(s, "render view", ["render", "view", "--at=-500,0,300", "--look", "0,0,100", "--out", str(png("view"))],
        files=(png("view"),))
    add(s, "render actor", ["render", "actor", "SelfTestCube", "--out", str(png("actor"))], files=(png("actor"),))
    add(s, "render asset", ["render", "asset", MAT_INST, "--out", str(png("asset"))], files=(png("asset"),))
    add(s, "render widget", ["render", "widget", WBP, "--out", str(png("widget"))], files=(png("widget"),))
    add(s, "save", ["save"], reject=(r"still_dirty\": \[[^\]]",))

    add(s, "config get --live", ["config", "get", "r.Shadow.Virtual.Enable", "--live"],
        expect=(r"^\s+editor now: \d, last set by \w+",))
    add(s, "config get --live (section)", ["config", "get", "/Script/EngineSettings.GameMapsSettings",
                                           "GameDefaultMap", "--live"],
        expect=(r"editor's loaded config: /Game/",), reject=(r"differs from the files", r"reads its settings from"))
    add(s, "config set (editor running)", ["config", "set", "SystemSettings", "r.SelfTest.Config", "1"],
        expect=(r"warning: the running editor read its ini files when it started",))
    add(s, "config unset (editor running)", ["config", "unset", "r.SelfTest.Config"], expect=(r"removed 1 line",),
        check=_config_clean)

    add(s, "tags add (editor)", ["tags", "add", "SelfTest.Live", "--comment", "live"],
        expect=(r"added SelfTest\.Live through the editor",))
    add(s, "tags list --live", ["tags", "list", "SelfTest", "--live"],
        expect=(r"^SelfTest\.Live\s+DefaultGameplayTags\.ini\s+# live",))
    add(s, "a Blueprint that uses the tag", py(f"""
factory = unreal.BlueprintFactory()
factory.set_editor_property('parent_class', unreal.Actor)
bp = unreal.AssetToolsHelpers.get_asset_tools().create_asset('BP_TagUser', {ROOT!r}, unreal.Blueprint, factory)
bpedit.add_variable(bp, 'UsedTag', 'struct:GameplayTag', '(TagName="SelfTest.Live")')
bpedit.compile(bp)
unreal.EditorAssetLibrary.save_loaded_asset(bp, False)
unreal.get_default_object(bp.generated_class()).get_editor_property('UsedTag').export_text()
""", "tag_user"), expect=(r"SelfTest\.Live",))
    add(s, "tags usage", ["tags", "usage", "SelfTest.Live"],
        expect=(rf"^{re.escape(ROOT)}/BP_TagUser$", r"^1 package\(s\) reference"))
    add(s, "tags remove (referenced)", ["tags", "remove", "SelfTest.Live"], code=2,
        expect=(r"still reference SelfTest\.Live",))
    add(s, "delete the Blueprint", py(f"unreal.EditorAssetLibrary.delete_asset('{ROOT}/BP_TagUser')", "tag_user_delete"),
        expect=(r"true",))
    add(s, "tags remove (editor)", ["tags", "remove", "SelfTest.Live"],
        expect=(r"removed SelfTest\.Live through the editor",), check=_tags_clean)

    add(s, "validate", ["validate", ROOT], expect=(r"^ok: 0 error",))
    add(s, "make a redirector", py(f"""
EAL = unreal.EditorAssetLibrary
ueh.duplicate({MAT!r}, {MAT_OLD!r})
mat.instance({MAT_OLD_INST!r}, parent={MAT_OLD!r})
assert EAL.consolidate_assets(EAL.load_asset({MAT!r}), [EAL.load_asset({MAT_OLD!r})]), 'consolidate_assets failed'
ueh.save()
'consolidated'
""", "redirector"), expect=(r"consolidated",))
    add(s, "validate finds it", ["validate", ROOT, "--checks", "redirectors"],
        expect=(rf"^warning\s+redirectors\s+{re.escape(MAT_OLD)}",))
    add(s, "validate --fix-redirectors", ["validate", ROOT, "--fix-redirectors"], expect=(r'"remaining": (\[\]|\{\})',))
    add(s, "validate after the fix", ["validate", ROOT, "--checks", "redirectors"], expect=(r"^ok: 0 error",),
        reject=(r"^warning\s+redirectors",))
    add(s, "bpdump", ["bpdump", ROOT, "--out", str(out / "bpdump-editor")], expect=(r"^[1-9]\d* Blueprints",),
        check=_bpdump_has_selftest)

    add(s, "import (running editor)", ["import", str(fx / "live"), "--to", f"{ROOT}/Imported"],
        expect=(r"T_SelfTest_Live\.png", r", 0 error\(s\)"))
    add(s, "import --status (changed)", _change_live_fixture, check=_import_status_changed)
    add(s, "import --reimport", ["import", "--reimport", f"{ROOT}/Imported"], expect=(r"T_SelfTest_Live",))
    add(s, "import --status (after)", ["import", "--status", f"{ROOT}/Imported"], expect=(r"^unchanged ",),
        reject=(r"^changed ",))

    add(s, "trace start", ["trace", "start", "selftest-editor"], expect=(r"^Tracing to .*selftest-editor\.utrace",))
    add(s, "a second of editor frames", py("yield ueh.wait_real(1.5)\n'waited'", "trace_pause"), expect=(r"waited",))
    add(s, "trace stop", ["trace", "stop", "--top", "3"], expect=(r"^selftest-editor: ", r"game thread \(GameThread\)",
                                                                   r"slowest game frames"))

    add(s, "livecoding", _edit_for_live_coding, timeout=900)
    add(s, "build --restart", ["build", "--restart", "--save"], timeout=3600, expect=(r"Editor ready",))
    add(s, "editor status after restart", ["editor", "status"], expect=(r"bridge: ok", rf"{re.escape(LEVEL)}"))

    # -- pie: Play-In-Editor on the template's level ----------------------------------------------------
    s = "pie"
    add(s, "editor running", ["editor", "start", "--no-throttle", "--timeout", "3600"], timeout=3700,
        expect=(r"already running|Editor ready",), gate=True)
    add(s, "open the template level", py(f"ueh.open_level({TEMPLATE_LEVEL!r})\nueh.level()", "open_template"),
        expect=(re.escape(TEMPLATE_LEVEL),), gate=True)
    add(s, "pie start --protect", ["pie", "start", "--protect"], expect=(r"PIE running",), gate=True)
    add(s, "pie status", ["pie", "status"], expect=(r'"pie": true',))
    add(s, "wait --game-seconds", ["wait", "--game-seconds", "1"], expect=(r"done after",))
    add(s, "jump (forced SpaceBar)", py("""
pc, pawn = ueh.player()
yield ueh.until(lambda: not pawn.get_movement_component().is_falling(), timeout=20, message='pawn on the ground')
z0 = peak = pawn.get_actor_location().z
yield from ueh.press('SpaceBar', 0.2)
end = ueh.game_time() + 1.5
while ueh.game_time() < end:
    peak = max(peak, pawn.get_actor_location().z)
    yield ueh.frames(1)
assert peak > z0 + 20, f'SpaceBar did not make the pawn jump: z {z0:.1f}, highest {peak:.1f}'
f'jumped {peak - z0:.0f} cm'
""", "jump"), expect=(r"jumped \d+ cm",))
    add(s, "press", ["press", "SpaceBar", "--hold", "0.1"], expect=(r"SpaceBar held",))
    add(s, "look (forced mouse)", py("""
pc, pawn = ueh.player()
y0 = pc.get_control_rotation().yaw
yield from ueh.mouse(20, 0, 0.3)
y1 = pc.get_control_rotation().yaw
assert abs(y1 - y0) > 1, f'mouse X did not turn the view: yaw {y0:.2f} -> {y1:.2f}'
f'turned {abs(y1 - y0):.0f} degrees'
""", "look"), expect=(r"turned \d+ degrees",))
    add(s, "mouse", ["mouse", "5", "0", "--for", "0.2"], expect=(r"mouse \(5\.0, 0\.0\)",))
    add(s, "input active", ["input", "active"], expect=(r"IMC_Default",))
    content = ("Content/SelfTest/Input/IMC_SelfTest.uasset",)
    add(s, "input add", ["input", "add", IMC, "--priority", "1"], needs=content)
    add(s, "input active (added)", ["input", "active"], expect=(r"IMC_SelfTest",), needs=content)
    add(s, "input remove", ["input", "remove", IMC], needs=content)
    add(s, "input active (removed)", ["input", "active"], reject=(r"IMC_SelfTest",), needs=content)

    widget = ("Content/SelfTest/WBP_SelfTest.uasset",)
    add(s, "ui open", ["ui", "open", WBP], expect=(r"WBP_SelfTest",), needs=widget)
    add(s, "ui wait", ["ui", "wait", "Press me"], expect=(r'"found"',), needs=widget)
    add(s, "ui tree", ["ui", "tree"], expect=(r"Press me", r"PressMeButton"), needs=widget)
    add(s, "ui text", ["ui", "text", "Title"], expect=(r"UETK self-test",), needs=widget)
    add(s, "ui click", ["ui", "click", "Press me"], needs=widget)
    add(s, "ui text (after the click)", ["ui", "text", "Title"], expect=(r"Pressed",), needs=widget)
    add(s, "ui type", ["ui", "type", "NameField", "Ada"], needs=widget)
    add(s, "ui text (typed)", ["ui", "text", "NameField"], expect=(r"Ada",), needs=widget)
    add(s, "ui set", ["ui", "set", "VolumeSlider", "0.3"], needs=widget)
    add(s, "render widget --pie", ["render", "widget", WBP, "--pie", "--out", str(png("widget-pie"))],
        files=(png("widget-pie"),), needs=widget)

    add(s, "spawn in the game", ["py", "--log", "all", "-f", str(fx / "py" / "spawn_game.py")],
        expect=(r"spawned with Health=42", r"uetk-selftest BeginPlay"), needs=("Content/SelfTest/BP_SelfTest.uasset",))
    add(s, "render pie", ["render", "pie", "--out", str(png("pie"))], files=(png("pie"),))
    add(s, "exec --pie", ["exec", "stat unit", "--pie"])
    add(s, "perf run", ["perf", "run", "selftest-base", "--seconds", "2", "--settle", "1"],
        expect=(r"saved .*selftest-base\.json",))
    add(s, "perf run --exec", ["perf", "run", "selftest-half", "--seconds", "2", "--settle", "1", "--exec",
                               "r.ScreenPercentage 50"], expect=(r"saved .*selftest-half\.json",))
    add(s, "perf compare", ["perf", "compare", "selftest-base", "selftest-half"], expect=(r"FrameTime",))
    add(s, "perf list", ["perf", "list"], expect=(r"^selftest-base ", r"^selftest-half "))
    add(s, "exec --pie (put back)", ["exec", "r.ScreenPercentage 100", "--pie"])
    add(s, "trace run", ["trace", "run", "selftest-pie", "--seconds", "2", "--settle", "1"],
        expect=(r"^selftest-pie: 2\.\d+ s \(region 'uetk'\)", r"game thread \(GameThread\)", r"GPU \(",
                r"slowest game frames"))
    add(s, "trace summarize", ["trace", "summarize", "selftest-pie", "--top", "3", "--frames", "1"],
        expect=(r"game thread \(GameThread\)",))
    add(s, "trace list", ["trace", "list"], expect=(r"^selftest-pie .* MB  game thread", r"^selftest-editor "))
    add(s, "mem run", ["mem", "run", "selftest-pie"], expect=(r"^selftest-pie: ", r"process: \d+ MB physical",
                                                               r"objects: \d+", r"textures: \d+"))
    add(s, "mem summarize", ["mem", "summarize", "selftest-pie", "--top", "3"], expect=(r"objects: \d+",))
    add(s, "mem list", ["mem", "list"], expect=(r"^selftest-pie .* process \d+ MB",))
    add(s, "pie stop", ["pie", "stop"], expect=(r"PIE stopped",))
    add(s, "snapshot status (protect)", ["snapshot", "status"], expect=(r"restored",))

    # -- close ---------------------------------------------------------------------------------------------
    s = "close"
    add(s, "save", ["save"])
    add(s, "editor stop", ["editor", "stop"], expect=(r"Editor closed",), timeout=300)
    add(s, "editor status", ["editor", "status"], expect=(r"editor: not running",))
    add(s, "kill", ["kill"], expect=(r"No Unreal processes",))

    # -- net: game processes ---------------------------------------------------------------------------
    s = "net"
    add(s, "net start", ["net", "start", "--clients", "1", "--timeout", "900"], timeout=1000,
        expect=(r"Talk to them",), gate=True)
    add(s, "net status", ["net", "status"], expect=(r"^server\s+pid", r"^client1\s+pid"))
    add(s, "py (server)", ["--instance", "server", "py", "ueh.net_info()['role']"], expect=(r"listen_server",))
    add(s, "py (client)", ["--instance", "client1", "py", "ueh.net_info()['role']"], expect=(r"^client$",))
    add(s, "exec (client)", ["--instance", "client1", "exec", "stat fps"])
    add(s, "wait (client)", ["--instance", "client1", "wait", "--game-seconds", "1"], expect=(r"done after",))
    add(s, "spawn on the server", ["--instance", "server", "py", f"ueh.spawn({BP!r}, (0, 0, 300))['name']"],
        expect=(r"BP_SelfTest",), needs=("Content/SelfTest/BP_SelfTest.uasset",))
    add(s, "replicated to the client", ["--instance", "client1", "py", "-f", str(fx / "py" / "net_seen.py")],
        expect=(r"client sees 1 BP_SelfTest",), needs=("Content/SelfTest/BP_SelfTest.uasset",))
    add(s, "net run", ["net", "run", str(SCRIPTS / "net_smoke_test.py")], expect=(r"ok: everyone connected",))
    add(s, "net logs", ["net", "logs", "--tail", "20"], expect=(r"^(server|client1)\s",))
    add(s, "log (client)", ["--instance", "client1", "log", "--tail", "5"], expect=(r"^# ",))
    add(s, "trace run (server)", ["--instance", "server", "trace", "run", "selftest-server", "--seconds", "1",
                                  "--settle", "0"], expect=(r"game thread \(GameThread\)",))
    add(s, "mem run (server)", ["--instance", "server", "mem", "run", "selftest-server"],
        expect=(r"process: \d+ MB physical",))
    add(s, "mem compare", ["mem", "compare", "selftest-pie", "selftest-server"], expect=(r"^process physical ",))
    add(s, "net stop", ["net", "stop"])
    add(s, "net status (stopped)", ["net", "status"], expect=(r"No net session",))

    # -- package -------------------------------------------------------------------------------------------
    add("package", "package", ["package", "--out", str(out / "package")], timeout=7200,
        check=lambda run: None if list((run.out / "package").rglob(f"{run.name}.exe")) else
        f"no {run.name}.exe under {run.out / 'package'}")
    return steps


# Steps that do more than run one command. Their docstrings are what --list and the report show.

def _change_snapshot_files(r):
    """change Saved/SelfTestState, then ue.py snapshot status --name selftest"""
    state = r.project / "Saved/SelfTestState"
    (state / "kept.txt").write_text("changed\n", encoding="utf-8")
    (state / "added.txt").write_text("new\n", encoding="utf-8")
    return r.ue_checked(["snapshot", "status", "--name", "selftest"])


def _snapshot_status(r):
    text = r.last_output
    return None if "kept.txt" in text and "added.txt" in text else "snapshot status doesn't list both changed files"


def _snapshot_restored(r):
    state = r.project / "Saved/SelfTestState"
    if (state / "added.txt").exists():
        return "added.txt is still there after the restore"
    kept = (state / "kept.txt").read_text(encoding="utf-8") if (state / "kept.txt").exists() else None
    return None if kept == "original\n" else f"kept.txt holds {kept!r} after the restore, not 'original'"


def _tags_clean(r):
    ini = r.project / "Config/DefaultGameplayTags.ini"
    text = ini.read_text(encoding="utf-8", errors="replace") if ini.exists() else ""
    return "a SelfTest tag or redirect is still in DefaultGameplayTags.ini" if "SelfTest." in text else None


def _config_clean(r):
    ini = r.project / "Config/DefaultEngine.ini"
    text = ini.read_text(encoding="utf-8", errors="replace") if ini.exists() else ""
    if "r.SelfTest.Config" in text:
        return "r.SelfTest.Config is still in DefaultEngine.ini after unset"
    return "unset left an empty [SystemSettings] section" if "[SystemSettings]\n\n" in text + "\n" else None


def _bpdump_has_selftest(r):
    index = r.out / "bpdump-editor" / "txt" / "_index.txt"
    if not index.exists():
        return f"no {index}"
    text = index.read_text(encoding="utf-8", errors="replace")
    missing = [n for n in ("BP_SelfTest", "WBP_SelfTest") if n not in text]
    return f"_index.txt doesn't list {', '.join(missing)}" if missing else None


def _change_live_fixture(r):
    """rewrite fixtures/live/T_SelfTest_Live.png bigger, then ue.py import --status /Game/SelfTest/Imported"""
    write_png(r.fixtures / "live" / "T_SelfTest_Live.png", 128, 128, lambda x, y: (x * 2, 255 - y * 2, 128))
    return r.ue_checked(["import", "--status", f"{ROOT}/Imported"])


def _import_status_changed(r):
    return None if re.search(r"^changed\s+\S*T_SelfTest_Live", r.last_output, re.M) else \
        "import --status doesn't report T_SelfTest_Live as changed"


def _edit_for_live_coding(r):
    """change the test .cpp, then ue.py livecoding"""
    path = r.test_cpp
    path.write_text(path.read_text(encoding="utf-8").replace(*LIVE_CODING_EDIT), encoding="utf-8")
    output = r.ue_checked(["livecoding", "--timeout", "800"], timeout=900)
    if "patch applied" not in output and "no code changes" not in output:
        raise AssertionError("livecoding didn't report a patch")
    return output


# --------------------------------------------------------------------------------------------------- fixtures

def write_png(path, width, height, pixel):
    """An 8-bit RGB PNG; pixel(x, y) -> (r, g, b)."""
    rows = b"".join(b"\x00" + bytes(c for x in range(width) for c in pixel(x, y)) for y in range(height))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def write_wav(path, seconds=0.25, rate=22050, hz=440.0):
    """A 16-bit mono sine tone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * hz * i / rate)))
                      for i in range(int(seconds * rate)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)


def write_obj(path, size=50.0):
    """A cube with UVs, as quads."""
    path.parent.mkdir(parents=True, exist_ok=True)
    corners = [(x, y, z) for x in (-size, size) for y in (-size, size) for z in (-size, size)]
    faces = [(1, 2, 4, 3), (5, 7, 8, 6), (1, 5, 6, 2), (3, 4, 8, 7), (1, 3, 7, 5), (2, 6, 8, 4)]
    lines = ["# UnrealToolkit self-test cube"] + [f"v {x} {y} {z}" for x, y, z in corners]
    lines += ["vt 0 0", "vt 1 0", "vt 1 1", "vt 0 1"]
    lines += ["f " + " ".join(f"{v}/{i + 1}" for i, v in enumerate(face)) for face in faces]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


SPECS = {
    "material.json": {"params": {"Tint": [1, 0.5, 0.2, 1], "Roughness": 0.5},
                      "out": {"base_color": "Tint.rgb", "roughness": "Roughness", "metallic": 0}},
    "input.json": {"actions": {IA: {"type": "bool", "description": "UnrealToolkit self-test"}},
                   "contexts": {IMC: {"mappings": {"IA_SelfTest": ["K", "Gamepad_FaceButton_Top"]}}}},
    "widget.json": {"parent": "UserWidget", "root": {"type": "CanvasPanel", "name": "Root", "children": [
        {"type": "VerticalBox", "name": "Panel",
         "slot": {"anchors": [0.5, 0.5, 0.5, 0.5], "alignment": [0.5, 0.5], "auto_size": True},
         "children": [
             {"type": "TextBlock", "name": "Title", "text": "UETK self-test", "font_size": 24},
             {"type": "Button", "name": "PressMeButton", "text": "Press me", "slot": {"padding": 8}},
             {"type": "EditableTextBox", "name": "NameField"},
             {"type": "Slider", "name": "VolumeSlider"},
             {"type": "CheckBox", "name": "OptionBox"}]}]}},
}

PY_FILES = {
    "spawn_game.py": f"""
info = ueh.spawn({BP!r}, (0, 0, 300), world='game', props={{'Health': 42}})
a = ueh.actor(info['name'], world='game')
yield ueh.frames(2)
found = ueh.actors(cls='BP_SelfTest', world='game')
assert len(found) == 1, found
health = a.get_editor_property('Health')
assert abs(health - 42) < 1e-3, f'Health is {{health}}, not 42: props were set too late'
f'spawned with Health={{health:g}}'
""",
    "net_seen.py": """
seen = yield ueh.until(lambda: ueh.actors(cls='BP_SelfTest', world='game'), timeout=30,
                       message='the server-spawned BP_SelfTest on the client')
f'client sees {len(seen)} BP_SelfTest'
""",
}


def write_fixtures(r):
    shutil.rmtree(r.fixtures, ignore_errors=True)
    imp = r.fixtures / "import"
    write_png(imp / "T_SelfTest_Color.png", 64, 64, lambda x, y: (x * 4, y * 4, 160))
    write_png(imp / "T_SelfTest_N.png", 64, 64, lambda x, y: (128, 128, 255))
    write_wav(imp / "S_SelfTest.wav")
    write_obj(imp / "SM_SelfTest.obj")
    write_png(r.fixtures / "live" / "T_SelfTest_Live.png", 64, 64, lambda x, y: (255 - x * 4, y * 4, 64))
    for name, spec in SPECS.items():
        path = r.fixtures / "specs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(spec, indent=1), encoding="utf-8")
    for name, code in PY_FILES.items():
        path = r.fixtures / "py" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code.strip() + "\n", encoding="utf-8")


# --------------------------------------------------------------------------------------------------- running

def find_engine(spec):
    """(engine root, 'major.minor.patch') from a version like 5.8 or an engine folder."""
    path = Path(spec)
    candidates = [path] if path.is_dir() else [_engine_from_registry(spec), _engine_from_launcher_manifest(spec)]
    for root in candidates:
        if root and (root / "Engine/Binaries/Win64/UnrealEditor.exe").exists():
            v = json.loads((root / "Engine/Build/Build.version").read_text(encoding="utf-8-sig"))
            return root.resolve(), f"{v['MajorVersion']}.{v['MinorVersion']}.{v['PatchVersion']}"
    sys.exit(f"selftest: no Unreal Engine {spec} found (registry, Epic launcher manifest). Pass its folder instead.")


class Run:
    def __init__(self, args):
        self.args = args
        self.engine_root, self.version = find_engine(args.engine)
        self.major_minor = ".".join(self.version.split(".")[:2])
        self.name = "UETKSelfTest" + self.major_minor.replace(".", "")
        self.work = Path(args.work).resolve()
        self.project = self.work / self.name
        self.uproject = self.project / f"{self.name}.uproject"
        self.test_cpp = self.project / "Source" / self.name / "Tests" / "UETKSelfTestTests.cpp"
        self.fixtures = self.work / "fixtures"
        self.out = self.work / "out"
        self.env = dict(os.environ, UETK_ENGINE_ROOT=str(self.engine_root), PYTHONIOENCODING="utf-8",
                        PYTHONUTF8="1")
        self.results = []
        self.broken = set()  # stages with a failed gate
        self.editor_down = None  # why the editor stages stopped, once the editor stopped answering
        self.last_output = ""

    # -- commands --------------------------------------------------------------------------------------------

    def ue(self, args, timeout=600):
        """Run ue.py; (exit code or None on a timeout, output)."""
        cmd = UE_CMD + ["--project", str(self.uproject)] + [str(a) for a in args]
        try:
            proc = subprocess.run(cmd, cwd=str(self.project), env=self.env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
            return proc.returncode, _text(proc.stdout)
        except subprocess.TimeoutExpired as exc:
            return None, _text(exc.stdout) + f"\n(selftest: timed out after {timeout:.0f}s)"

    def ue_checked(self, args, timeout=600):
        """ue.py for a function step: its output, or AssertionError when it exits non-zero."""
        code, output = self.ue(args, timeout)
        self.last_output = output
        if code != 0:
            raise AssertionError(f"`ue.py {subprocess.list2cmdline([str(a) for a in args])}` exited {code}\n{output}")
        return output

    # -- preparing -------------------------------------------------------------------------------------------

    def running_processes(self):
        """This project's Unreal processes (editor, headless, game ...)."""
        from uetk import procs
        from uetk.project import Project
        os.environ["UETK_ENGINE_ROOT"] = str(self.engine_root)  # Project finds the engine the run uses
        return procs.project_processes(Project(str(self.uproject))) if self.uproject.exists() else []

    def prepare(self, stages):
        self.work.mkdir(parents=True, exist_ok=True)
        if self.uproject.exists() and self.running_processes():
            sys.exit(f"selftest: Unreal processes of {self.uproject} are running; close them first "
                     f"(`ue.py --project {self.uproject} kill`).")
        if self.args.fresh and self.project.exists():
            say(f"Deleting {self.project} (--fresh) ...")
            shutil.rmtree(self.project)
        if not self.uproject.exists():
            say(f"Making {self.name} from {self.args.template} (UE {self.version}) in {self.project} ...")
            proc = subprocess.run([sys.executable, str(SCRIPTS / "new_from_template.py"), str(self.engine_root),
                                   self.args.template, str(self.project), self.name, self.major_minor],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if proc.returncode != 0:
                sys.exit("selftest: new_from_template.py failed:\n" + proc.stdout.decode("utf-8", "replace"))
        # The same starting point every run: the test source without the Live Coding edit, no content from earlier
        # runs, empty outputs, fresh fixtures.
        self.test_cpp.parent.mkdir(parents=True, exist_ok=True)
        if not self.test_cpp.exists() or self.test_cpp.read_text(encoding="utf-8") != TEST_CPP:
            self.test_cpp.write_text(TEST_CPP, encoding="utf-8")
        for folder in ("SelfTest", "SelfTestHeadless"):
            for sub in ("", "__ExternalActors__/", "__ExternalObjects__/"):
                shutil.rmtree(self.project / "Content" / f"{sub}{folder}", ignore_errors=True)
        state = self.project / "Saved/SelfTestState"
        shutil.rmtree(state, ignore_errors=True)
        state.mkdir(parents=True)
        (state / "kept.txt").write_text("original\n", encoding="utf-8")
        shutil.rmtree(self.out, ignore_errors=True)
        self.out.mkdir(parents=True)
        write_fixtures(self)

    # -- steps -----------------------------------------------------------------------------------------------

    def run_step(self, step):
        for f in step.files:
            Path(f).unlink(missing_ok=True)
        started = time.time()
        if isinstance(step.run, list):
            code, output = self.ue(step.run, step.timeout)
            self.last_output = output
        else:
            self.last_output = ""
            try:
                output, code = step.run(self) or "", 0
            except Exception as exc:  # the step's own check failed, or the command did
                output, code = f"{type(exc).__name__}: {exc}", 1
        seconds = time.time() - started
        problems = [] if code == step.code else [f"exit code {code}, expected {step.code}"]
        problems += [f"output lacks /{p}/" for p in step.expect if not re.search(p, output, re.M)]
        problems += [f"output has /{p}/" for p in step.reject if re.search(p, output, re.M)]
        problems += [f"no file {f}" for f in step.files if not Path(f).is_file() or not Path(f).stat().st_size]
        if not problems and step.check:
            problem = step.check(self)
            if problem:
                problems.append(problem)
        return {"stage": step.stage, "name": step.name, "command": step.command(), "status":
                "FAIL" if problems else "PASS", "exit_code": code, "seconds": round(seconds, 1),
                "problems": problems, "output": output}

    def skip(self, step, why):
        return {"stage": step.stage, "name": step.name, "command": step.command(), "status": "SKIP",
                "problems": [why], "seconds": 0}

    def execute(self, steps, stages):
        for step in steps:
            if step.stage not in stages:
                continue
            blocked = [n for n in NEEDS.get(step.stage, []) if n in self.broken]
            if blocked:
                self.broken.add(step.stage)
                result = self.skip(step, f"the {blocked[0]} stage failed")
            elif step.stage in self.broken:
                result = self.skip(step, "an earlier step of this stage that the rest needs failed")
            elif step.stage in EDITOR_STAGES and self.editor_down:
                result = self.skip(step, self.editor_down)
            elif [n for n in step.needs if not (self.project / n).exists()]:
                result = self.skip(step, "needs " + ", ".join(n for n in step.needs if not (self.project / n).exists()))
            else:
                print(f"  {step.stage:8} {step.name:34} ", end="", flush=True)
                result = self.run_step(step)
                if result["status"] == "FAIL" and step.gate:
                    self.broken.add(step.stage)
                if (result["status"] == "FAIL" and step.stage in EDITOR_STAGES
                        and EDITOR_DOWN.search(result["output"])):
                    self.editor_down = (f"the editor stopped answering at {step.stage}: {step.name} "
                                        f"(`ue.py crash` shows a crash)")
                print(f"{result['status']}  {result['seconds']:.1f}s", flush=True)
                if result["status"] == "FAIL" or self.args.verbose:
                    for problem in result["problems"]:
                        print(f"      ! {problem}")
                    tail = result["output"].rstrip().splitlines()[-(200 if self.args.verbose else 25):]
                    print("\n".join("      | " + line for line in tail))
            if result["status"] == "SKIP":
                print(f"  {step.stage:8} {step.name:34} SKIP  ({result['problems'][0]})")
            self.results.append(result)

    def cleanup(self):
        """Leave nothing running: the net session, PIE, the editor (unsaved changes discarded)."""
        try:
            running = self.running_processes()
        except Exception:  # noqa: BLE001 - cleanup must not hide the report
            running = [{"kind": "unknown"}]
        if not running:
            return
        say("Cleaning up: " + ", ".join(sorted({p['kind'] for p in running})) + " still running ...")
        self.ue(["net", "stop"], 120)
        if not self.editor_down:  # a frozen editor can't be asked to close
            self.ue(["editor", "stop", "--discard"], 300)
        if self.running_processes():
            self.ue(["kill"], 120)

    # -- report ----------------------------------------------------------------------------------------------

    def report(self, started):
        counts = {s: sum(1 for r in self.results if r["status"] == s) for s in ("PASS", "FAIL", "SKIP")}
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(started))
        folder = self.work / "reports"
        folder.mkdir(parents=True, exist_ok=True)
        header = {"toolkit": __version__, "commit": git_commit(), "engine": self.version,
                  "engine_root": str(self.engine_root), "template": self.args.template, "project": str(self.uproject),
                  "python": platform.python_version(), "started": time.strftime("%Y-%m-%d %H:%M:%S",
                                                                                 time.localtime(started)),
                  "minutes": round((time.time() - started) / 60, 1), "counts": counts}
        lines = [f"UnrealToolkit {header['toolkit']} ({header['commit']}) self-test on UE {self.version}, "
                 f"{self.args.template}, {header['started']}, {header['minutes']} min",
                 f"{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped", ""]
        for r in self.results:
            note = "" if r["status"] == "PASS" else "  " + "; ".join(r["problems"])
            lines.append(f"{r['status']}  {r['stage']:8} {r['name']:34} {r['seconds']:7.1f}s{note}")
        failures = [r for r in self.results if r["status"] == "FAIL"]
        for r in failures:
            lines += ["", f"--- {r['stage']}: {r['name']}  ({r['command']})"]
            lines += r["problems"] + r["output"].rstrip().splitlines()[-60:]
        text_path = folder / f"selftest-{self.version}-{stamp}.txt"
        json_path = text_path.with_suffix(".json")
        text_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        json_path.write_text(json.dumps(dict(header, steps=self.results), indent=1), encoding="utf-8")
        print()
        print(lines[1] + f" in {header['minutes']} min. Report: {text_path}")
        return 1 if counts["FAIL"] else 0


def _text(raw):
    """A child's output as text with \\n line ends (Windows writes \\r\\n, and re's $ stops only before \\n)."""
    return (raw or b"").decode("utf-8", errors="replace").replace("\r\n", "\n")


def git_commit():
    try:
        out = subprocess.run(["git", "-C", str(TOOLKIT), "describe", "--always", "--dirty"], capture_output=True,
                             text=True, timeout=10)
        return out.stdout.strip() or "not a git checkout"
    except (OSError, subprocess.SubprocessError):
        return "git unavailable"


def say(message):
    print(message, flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", default="5.8", help="engine version (5.8) or install folder (default 5.8)")
    parser.add_argument("--work", default=str(Path(tempfile.gettempdir()) / "uetk-selftest"),
                        help="folder for the project, fixtures, outputs and reports (default <temp>/uetk-selftest)")
    parser.add_argument("--template", default="TP_FirstPerson", help="engine template (default TP_FirstPerson; the "
                                                                     "PIE steps expect its level, player and input)")
    parser.add_argument("--stages", help=f"comma-separated, in this order: {','.join(STAGES)} "
                                         f"(default all but package)")
    parser.add_argument("--package", action="store_true", help="also run the package stage")
    parser.add_argument("--fresh", action="store_true", help="delete the project and make it again")
    parser.add_argument("--list", action="store_true", help="print the steps and exit")
    parser.add_argument("-v", "--verbose", action="store_true", help="print every step's output")
    args = parser.parse_args(argv)
    stages = args.stages.split(",") if args.stages else DEFAULT_STAGES + (["package"] if args.package else [])
    unknown = [s for s in stages if s not in STAGES]
    if unknown:
        parser.error(f"unknown stage(s) {', '.join(unknown)}; stages: {', '.join(STAGES)}")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if args.list:
        work = Path(tempfile.mkdtemp(prefix="uetk-selftest-list-"))
        try:
            r = argparse.Namespace(out=work / "out", fixtures=work / "fixtures", name="UETKSelfTest", version="5.8.0")
            for step in plan(r):
                if step.stage in stages:
                    print(f"{step.stage:8} {step.name:34} {step.command()}")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return 0

    r = Run(args)
    started = time.time()
    say(f"UnrealToolkit self-test: UE {r.version} ({r.engine_root}), {args.template}, stages {','.join(stages)}")
    r.prepare(stages)
    try:
        r.execute(plan(r), stages)
    except KeyboardInterrupt:
        say("\nInterrupted.")
    finally:
        r.cleanup()
    return r.report(started)


if __name__ == "__main__":
    sys.exit(main())
