"""`ue.py config`: project settings in Unreal's ini files, read the way the engine combines them.

A setting such as `[/Script/Engine.RendererSettings] r.Lumen.HardwareRayTracing` lives in a hierarchy of ini files
(UE 5.8 `GConfigLayers`, ConfigHierarchy.h): the engine's Base.ini and Base<Type>.ini, its per-platform files, the
project's Default<Type>.ini and per-platform files, the user's files, and last the Saved/Config file the editor writes
when settings change in its UI. Each line is a command (ConfigCacheIni.cpp, `ProcessCommand`):

    Key=Value    set: replaces the first value, or adds one        +Key=Value  add unless present
    .Key=Value   add even if present                              -Key=Value  remove that value
    !Key=...     clear every value                                ^Key=...    clear (empty array)

`get` replays those commands for one key and says which file set what; `set` writes the project's Default<Type>.ini
(or a platform's file) and warns when the value won't take effect: a later file overrides it, a console variable is
set at a higher priority elsewhere, or a running editor needs a restart. `--live` asks the running editor instead.

Console variables can be set from several sections, each at a priority (ConsoleManager.cpp, the table in
`ForEachCVarInSectionFromIni`'s caller; IConsoleManager.h `ECVF_SetBy*`): the highest priority wins, whatever the
file order. A scalability value ([ShadowQuality@3]) can't change a variable that Project Settings or [SystemSettings]
set, for example.

Not modelled: plugin config files, Restricted/ and Platforms/ folders, -ini: command-line overrides, ConfigRedirects,
arrays of structs keyed with @ and *.
"""
import json
import os
import re
from pathlib import Path

from .project import ToolkitError

# A console variable's priority by where it is set (higher wins). Values from IConsoleManager.h.
CVAR_PRIORITY = {"Scalability": 2, "ProjectSetting": 4, "SystemSettingsIni": 5, "DeviceProfile": 7,
                 "ConsoleVariablesIni": 10}
# Engine sections whose keys are console variables (ConsoleManager.cpp), in the order the engine applies them.
CVAR_SECTIONS = [
    ("SystemSettings", "SystemSettingsIni"),
    ("/Script/Engine.RendererSettings", "ProjectSetting"),
    ("/Script/Engine.RendererOverrideSettings", "ProjectSetting"),
    ("/Script/Engine.StreamingSettings", "ProjectSetting"),
    ("/Script/Engine.GarbageCollectionSettings", "ProjectSetting"),
    ("/Script/Engine.NetworkSettings", "ProjectSetting"),
    ("ConsoleVariables", "SystemSettingsIni"),
]
SCALABILITY_SECTION = re.compile(r"^(\w+)@(\w+)$")
DEVICE_PROFILE_SECTION = re.compile(r"^(.+) DeviceProfile$")
COMMANDS = {"": "set", "+": "add_unique", ".": "add", "-": "remove", "!": "clear", "^": "clear", "@": "struct_key",
            "*": "struct_key"}


# ----------------------------------------------------------------------------- reading ini files

def read_lines(path):
    """[(line number, text)] of an ini file in any of the encodings Unreal writes (UTF-8, UTF-8 with BOM, UTF-16)."""
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    return list(enumerate(text.splitlines(), 1))


def _unquote(value):
    """An ini value as the engine reads it: a value in double quotes loses them, and \\" \\\\ \\n \\t are unescaped
    (FParse::QuotedString)."""
    if not value.startswith('"'):
        return value
    out, i = [], 1
    while i < len(value) and value[i] != '"':
        if value[i] == "\\" and i + 1 < len(value):
            out.append({"n": "\n", "t": "\t"}.get(value[i + 1], value[i + 1]))
            i += 2
        else:
            out.append(value[i])
            i += 1
    return "".join(out)


def parse(lines):
    """[(section, line number, command, key, value)] from (line number, text) pairs, by ConfigCacheIni.cpp's rules: a
    [Section] line starts a section, a line starting with ; is a comment, a line without = is skipped, key and value
    are trimmed, a quoted value is unquoted, and a key's first character may be a command (+ - . ! ^ @ *)."""
    entries, section = [], None
    for number, text in lines:
        line = text.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        if section is None or line.startswith(";") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("~"):
            key = key[1:]
        command = key[:1] if key[:1] in COMMANDS and key[:1] else ""
        key = key[len(command):].strip()
        entries.append((section, number, COMMANDS[command], key, _unquote(value.strip())))
    return entries


def apply(values, command, value):
    """One command applied to a key's list of values, as FConfigFile::ProcessCommand does."""
    if command == "set":
        if values:
            values[0] = value
        else:
            values.append(value)
    elif command == "add_unique":
        if value not in values:
            values.append(value)
    elif command == "add":
        values.append(value)
    elif command == "remove":
        if value in values:
            values.remove(value)
    elif command == "clear":
        values.clear()
    return values


# ----------------------------------------------------------------------------- the hierarchy

def platform_chain(engine_dir, platform):
    """The platform's ini parents first, then the platform (DataDrivenPlatformInfo.ini IniParent): Windows reads
    VulkanPC's files before its own."""
    chain, seen, current = [], set(), platform
    while current and current not in seen:
        seen.add(current)
        chain.insert(0, current)
        info = Path(engine_dir) / "Config" / current / "DataDrivenPlatformInfo.ini"
        parent = None
        if info.exists():
            for section, _, _, key, value in parse(read_lines(info)):
                if section == "DataDrivenPlatformInfo" and key == "IniParent":
                    parent = value
        current = parent
    return chain


def _user_dirs():
    """{APPSETTINGS}, {USERSETTINGS} and {USER} on Windows (FWindowsPlatformProcess)."""
    home = Path.home()
    return (Path(os.environ.get("PROGRAMDATA") or "C:/ProgramData") / "Epic",
            Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local"),
            home / "Documents")


def layers(project, ini_type, platform="Windows", saved="WindowsEditor"):
    """[(layer name, path)] that make up one ini type, in the order the engine reads them (GConfigLayers), whether or
    not each file exists. The last is the Saved/Config file (`saved` is WindowsEditor for the editor, Windows for a
    game), which replaces the keys it has before applying its lines."""
    engine, root = Path(project.engine_dir), Path(project.root)
    chain = platform_chain(engine, platform)
    app, user_settings, user = _user_dirs()
    out = [("AbsoluteBase", engine / "Config/Base.ini"), ("Base", engine / f"Config/Base{ini_type}.ini")]
    out += [("BasePlatform", engine / f"Config/{p}/Base{p}{ini_type}.ini") for p in chain]
    out += [("ProjectDefault", root / f"Config/Default{ini_type}.ini"),
            ("ProjectGenerated", root / f"Config/Generated{ini_type}.ini")]
    out += [("EnginePlatform", engine / f"Config/{p}/{p}{ini_type}.ini") for p in chain]
    for p in chain:
        out += [("ProjectPlatform", root / f"Config/{p}/{p}{ini_type}.ini"),
                ("ProjectPlatformGenerated", root / f"Config/{p}/Generated{p}{ini_type}.ini")]
    out += [("AppSettingsDir", app / f"Unreal Engine/Engine/Config/System{ini_type}.ini"),
            ("UserSettingsDir", user_settings / f"Unreal Engine/Engine/Config/User{ini_type}.ini"),
            ("UserDir", user / f"Unreal Engine/Engine/Config/User{ini_type}.ini"),
            ("GameDirUser", root / f"Config/User{ini_type}.ini")]
    if saved:
        out.append(("Saved", root / f"Saved/Config/{saved}/{ini_type}.ini"))
    return out


def ini_types(project):
    """The ini types the engine and the project have files for (Base<Type>.ini, Default<Type>.ini)."""
    names = {p.stem[4:] for p in (Path(project.engine_dir) / "Config").glob("Base?*.ini")}
    names |= {p.stem[7:] for p in (Path(project.root) / "Config").glob("Default?*.ini")}
    return sorted(names)


def _entries(path, cache):
    key = str(path)
    if key not in cache:
        cache[key] = parse(read_lines(path)) if Path(path).exists() else []
    return cache[key]


def resolve(project, ini_type, section, key, platform="Windows", saved="WindowsEditor", cache=None):
    """The key's values after every layer, and the trace of what set them:
    {"values": [...], "trace": [{"layer", "file", "line", "command", "value"}]}. Section and key names compare
    case-insensitively, as the engine's do."""
    cache = {} if cache is None else cache
    values, trace = [], []
    want_section, want_key = section.casefold(), key.casefold()
    for layer, path in layers(project, ini_type, platform, saved):
        cleared = False
        for sec, number, command, k, value in _entries(path, cache):
            if sec.casefold() != want_section or k.casefold() != want_key or command == "struct_key":
                continue
            if layer == "Saved" and not cleared:  # a saved file replaces the key (FConfigFile::ApplyFile)
                values.clear()
                cleared = True
            apply(values, command, value)
            trace.append({"layer": layer, "file": str(path), "line": number, "command": command, "value": value})
    return {"values": values, "trace": trace}


def resolve_section(project, ini_type, section, platform="Windows", saved="WindowsEditor"):
    """{key: {"values": [...], "layer": the last layer that touched it}} for every key of a section."""
    cache, keys = {}, {}
    for layer, path in layers(project, ini_type, platform, saved):
        for sec, _, _, k, _ in _entries(path, cache):
            if sec.casefold() == section.casefold():
                keys.setdefault(k.casefold(), k)
    out = {}
    for name in sorted(keys.values(), key=str.casefold):
        r = resolve(project, ini_type, section, name, platform, saved, cache)
        out[name] = {"values": r["values"], "layer": r["trace"][-1]["layer"] if r["trace"] else None}
    return out


def types_with_section(project, section, platform="Windows", saved="WindowsEditor"):
    """The ini types whose files have a [section]."""
    found, cache = [], {}
    for ini_type in ini_types(project):
        for _, path in layers(project, ini_type, platform, saved):
            if any(sec.casefold() == section.casefold() for sec, *_ in _entries(path, cache)):
                found.append(ini_type)
                break
    return found


def pick_type(project, section, ini_type=None):
    """The --type given, else the one ini type that has [section]."""
    if ini_type:
        known = ini_types(project)
        match = next((t for t in known if t.casefold() == ini_type.casefold()), None)
        if not match:
            raise ToolkitError(f"--type {ini_type}: no Base{ini_type}.ini or Default{ini_type}.ini; known types: "
                               + ", ".join(known))
        return match
    found = types_with_section(project, section)
    if len(found) == 1:
        return found[0]
    if not found:
        raise ToolkitError(f"no ini file has a [{section}] section; give --type (Engine, Game, Input, ...)"
                           + (" or check the class's config file with --live" if section.startswith("/Script/")
                              else ""))
    raise ToolkitError(f"[{section}] is in more than one ini type ({', '.join(found)}); give --type")


# ----------------------------------------------------------------------------- console variables

def cvar_sources(project, name, platform="Windows", saved="WindowsEditor"):
    """Every ini place that sets console variable `name`, highest priority first:
    [{"priority", "set_by", "where", "values", "trace"}]. Sections of one priority are listed in the order the engine
    applies them, the last one winning."""
    cache, found = {}, []
    order = 0
    for section, set_by in CVAR_SECTIONS:
        r = resolve(project, "Engine", section, name, platform, saved, cache)
        if r["trace"]:
            found.append({"set_by": set_by, "where": f"Engine [{section}]", "section": section, "type": "Engine",
                          "values": r["values"], "trace": r["trace"], "order": order})
        order += 1
    scalability_sections = set()
    for _, path in layers(project, "Scalability", platform, saved):
        scalability_sections |= {sec for sec, *_ in _entries(path, cache) if SCALABILITY_SECTION.match(sec)}
    # Listed level by level (0, 1, 2, 3, Cine): placed in reverse, as the final sort puts the last-placed first.
    for section in sorted(scalability_sections, key=_level_key, reverse=True):
        r = resolve(project, "Scalability", section, name, platform, saved, cache)
        if r["trace"]:
            found.append({"set_by": "Scalability", "where": f"Scalability [{section}] (when that level is active)",
                          "section": section, "type": "Scalability", "values": r["values"], "trace": r["trace"],
                          "order": order})
        order += 1
    profiles = set()
    for _, path in layers(project, "DeviceProfiles", platform, saved):
        profiles |= {sec for sec, *_ in _entries(path, cache) if DEVICE_PROFILE_SECTION.match(sec)}
    prefix = name.casefold() + "="
    for section in sorted(profiles, key=str.casefold):
        r = resolve(project, "DeviceProfiles", section, "CVars", platform, saved, cache)
        values = [v.split("=", 1)[1] for v in r["values"] if v.casefold().startswith(prefix)]
        trace = [t for t in r["trace"] if t["value"].casefold().startswith(prefix)]
        if trace:
            found.append({"set_by": "DeviceProfile", "where": f"DeviceProfiles [{section}] (when that profile is "
                          "active)", "section": section, "type": "DeviceProfiles", "values": values[-1:],
                          "trace": trace, "order": order})
        order += 1
    startup = Path(project.engine_dir) / "Config/ConsoleVariables.ini"
    for sec, number, command, k, value in _entries(startup, cache):
        if sec == "Startup" and k.casefold() == name.casefold():
            found.append({"set_by": "ConsoleVariablesIni", "where": "the engine's ConsoleVariables.ini [Startup] "
                          "(every project on this engine)", "section": "Startup", "type": None, "values": [value],
                          "trace": [{"layer": "Engine", "file": str(startup), "line": number, "command": command,
                                     "value": value}], "order": order})
    for f in found:
        f["priority"] = CVAR_PRIORITY[f["set_by"]]
    return sorted(found, key=lambda f: (-f["priority"], -f["order"]))


def _level_key(section):
    group, level = SCALABILITY_SECTION.match(section).groups()
    return group.casefold(), int(level) if level.isdigit() else 99


def cvar_winner(sources):
    """The source whose value applies, or None when only scalability or device profile sections set it (which one
    applies depends on the quality level or profile in use)."""
    for f in sources:
        if f["set_by"] in ("Scalability", "DeviceProfile"):
            continue
        if f["values"]:
            return f
    return None


def looks_like_cvar(text):
    """True for a console variable name (r.Shadow.Virtual.Enable), not a section ([/Script/...], SystemSettings)."""
    return "." in text and "/" not in text and " " not in text and "@" not in text


# ----------------------------------------------------------------------------- writing

def target_file(project, ini_type, platform=None):
    """The project file `set` writes: Config/Default<Type>.ini, or Config/<Platform>/<Platform><Type>.ini."""
    root = Path(project.root)
    return root / f"Config/{platform}/{platform}{ini_type}.ini" if platform else root / f"Config/Default{ini_type}.ini"


def write(path, section, key, value=None, remove=False):
    """Set key=value in [section] of a project ini (replacing every plain `key=` line there), or with remove take the
    plain lines out. Keeps the file's encoding and line endings. Returns what changed, for the report."""
    from .state import _read_ini, _write_ini
    lines, encoding, newline = _read_ini(Path(path))
    header, end = None, len(lines)
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if header is not None:
                end = i
                break
            if s[1:-1].casefold() == section.casefold():
                header = i
    plain = []
    if header is not None:
        for i in range(header + 1, end):
            s = lines[i].strip()
            if "=" in s and not s.startswith(";"):
                k = s.split("=", 1)[0].strip().lstrip("~")
                if k.casefold() == key.casefold():
                    plain.append(i)
    if remove:
        if not plain:
            return "nothing to remove"
        for i in reversed(plain):
            del lines[i]
        end -= len(plain)
        note = ""
        if not any(lines[i].strip() for i in range(header + 1, end)):  # the section is empty now: drop it
            del lines[header:end]
            if header > 0 and not lines[header - 1].strip():
                del lines[header - 1]
            note = " and the empty section"
        _write_ini(Path(path), lines, encoding, newline)
        return f"removed {len(plain)} line(s){note}"
    line = f"{key}={_quote(value)}"
    if plain:
        existing = lines[plain[0]].strip().split("=", 1)[0].strip().lstrip("~")
        lines[plain[0]] = f"{existing}={_quote(value)}"  # the key as the file spells it
        for i in reversed(plain[1:]):
            del lines[i]
        action = "replaced"
    elif header is not None:
        insert = end
        while insert > header + 1 and not lines[insert - 1].strip():
            insert -= 1
        lines.insert(insert, line)
        action = "added to the section"
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"[{section}]", line]
        action = "added a new section"
    _write_ini(Path(path), lines, encoding, newline)
    return action


def _quote(value):
    """A value as written to an ini: quoted only when the engine would otherwise trim or misread it."""
    if value != value.strip() or value.startswith('"'):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


# ----------------------------------------------------------------------------- warnings

def check(project, ini_type, section, key, value=None, platform=None, editor_running=False, live=None):
    """Why a setting might not take effect: [warning text]. `value` is the value just written (None after unset)."""
    warnings = []
    r = resolve(project, ini_type, section, key)
    written = str(target_file(project, ini_type, platform))
    later = [t for t in r["trace"] if t["layer"] in ("ProjectPlatform", "ProjectPlatformGenerated", "AppSettingsDir",
                                                       "UserSettingsDir", "UserDir", "GameDirUser", "Saved")
             and t["file"] != written]
    if value is not None and r["values"][:1] != [value] and later:
        t = later[-1]
        warnings.append(f"{short_path(project, t['file'])}:{t['line']} ({t['layer']}) comes later and sets {key} to {t['value']!r}, so "
                        f"it resolves to {r['values'][0] if r['values'] else 'nothing'!r}"
                        + (": the Saved file holds changes made in the editor's UI; remove the line there, or make "
                           "the change in the editor" if t["layer"] == "Saved" else ""))
    if ini_type == "Scalability" and not (SCALABILITY_SECTION.match(section) or section == "ScalabilitySettings"):
        warnings.append(f"the engine reads only [<Group>@<level>] sections (ShadowQuality@3, ...) and "
                        f"[ScalabilitySettings] from Scalability ini files; [{section}] does nothing")
    if ini_type == "Scalability" and SCALABILITY_SECTION.match(section) and looks_like_cvar(key):
        winner = cvar_winner(cvar_sources(project, key))
        if winner and winner["priority"] > CVAR_PRIORITY["Scalability"]:
            warnings.append(f"{key} is also set in {winner['where']} ({winner['set_by']}, priority "
                            f"{winner['priority']}), which outranks scalability: this section can't change it")
    if ini_type == "Engine" and looks_like_cvar(key):
        sources = cvar_sources(project, key)
        mine = next((s for s in sources if s["section"].casefold() == section.casefold()), None)
        above = [s for s in sources if mine and s["priority"] > mine["priority"] and s["values"]
                 and s["values"][-1] != (value if value is not None else None)]
        for s in above:
            warnings.append(f"{key} is also set to {s['values'][-1]!r} in {s['where']} ({s['set_by']}, priority "
                            f"{s['priority']} over {mine['set_by']} {mine['priority']})")
    if not section.startswith("/Script/") and not any(
            sec.casefold() == section.casefold() for _, path in layers(project, ini_type)
            if str(path) != written for sec, *_ in _entries(path, {})):
        warnings.append(f"no other {ini_type} ini file has a [{section}] section: is the name right?")
    if live and live.get("class_config") and live["class_config"].casefold() != ini_type.casefold():
        warnings.append(f"{section} reads its settings from {live['class_config']} ini files, not {ini_type}")
    if editor_running:
        hint = (f"; to try it now, `ue.py exec \"{key} {value}\"`" if value is not None and looks_like_cvar(key)
                and not (live or {}).get("read_only") else "")
        warnings.append("the running editor read its ini files when it started: restart it (`ue.py editor restart`) "
                        "for this to apply" + hint)
    if live and live.get("read_only"):
        warnings.append(f"{key} is read-only once the engine has started: only a restart applies a new value")
    return warnings


# ----------------------------------------------------------------------------- live values (the running editor)

LIVE_CODE = """
import json
_lib = unreal.UETKConfigLibrary
_out = {{}}
if {cvar!r}:
    _out['cvar'] = json.loads(_lib.describe_console_variable({cvar!r}))
if {section!r}:
    _out['config'] = json.loads(_lib.get_config_values({ini_type!r}, {section!r}, {key!r}))
    if {section!r}.startswith('/Script/'):
        _out['class'] = json.loads(_lib.describe_config_class({section!r}))
_out
"""


def live_code(ini_type=None, section=None, key=None, cvar=None):
    return LIVE_CODE.format(ini_type=ini_type or "", section=section or "", key=key or "", cvar=cvar or "")


# ----------------------------------------------------------------------------- output

def format_trace(project, trace, key):
    lines = []
    for t in trace:
        prefix = {"set": "", "add_unique": "+", "add": ".", "remove": "-", "clear": "!"}.get(t["command"], "")
        lines.append(f"    {t['layer']:24} {prefix}{key}={t['value']}   ({short_path(project, t['file'])}:{t['line']})")
    return lines


def short_path(project, path):
    """A path relative to the project, or to the engine as Engine/..., where it is inside one."""
    path = Path(path)
    for base, prefix in ((Path(project.root), ""), (Path(project.engine_dir), "Engine/")):
        try:
            return prefix + path.relative_to(base).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def format_value(values):
    if not values:
        return "(not set: the code's default)"
    return values[0] if len(values) == 1 else json.dumps(values)
