# Project settings

`ue.py config` reads and writes a project's ini files the way the engine combines them, and says when a value won't
take effect. Most settings in Project Settings, and every console variable a project sets, live in ini files, and a
value written to the wrong file, or overridden by a file read later, does nothing without an error.

```
ue.py config get /Script/EngineSettings.GameMapsSettings GameDefaultMap     # the value, and every file that set it
ue.py config get r.Shadow.Virtual.Enable                                   # a console variable: every place, by priority
ue.py config set /Script/EngineSettings.GameMapsSettings GameDefaultMap /Game/Maps/Main.Main
ue.py config set r.Tonemapper.Sharpen 0.5                                   # a console variable: the right section is picked
ue.py config set ShadowQuality@3 r.Shadow.MaxResolution 2048 --type Scalability
ue.py config unset r.Tonemapper.Sharpen
ue.py config list /Script/Engine.RendererSettings                           # every key of a section, resolved
ue.py config list --type Input                                              # the files of one type, in order
ue.py config get r.Shadow.Virtual.Enable --live                             # also what the running editor has
```

```
[/Script/EngineSettings.GameMapsSettings] GameDefaultMap  (Engine)
  = /Game/FirstPerson/Lvl_FirstPerson.Lvl_FirstPerson
    Base                     GameDefaultMap=/Engine/Maps/Templates/OpenWorld   (Engine/Config/BaseEngine.ini:15)
    ProjectDefault           GameDefaultMap=/Game/FirstPerson/Lvl_FirstPerson.Lvl_FirstPerson   (Config/DefaultEngine.ini:14)
```

## How the files combine

Each ini type (Engine, Game, Input, Editor, Scalability, DeviceProfiles, ...) is read from a list of files, later ones
on top of earlier ones (UE 5.8 `GConfigLayers` in `ConfigHierarchy.h`): the engine's `Base.ini` and
`Base<Type>.ini`, its per-platform `Base<Platform><Type>.ini`, the project's `Default<Type>.ini`, the engine's and
then the project's `<Platform>/<Platform><Type>.ini`, user files, and last `Saved/Config/WindowsEditor/<Type>.ini`
(`Windows/` for a game, `--game`), where the editor writes settings changed in its UI. Windows reads its parent
platform VulkanPC's files first. `config list --type Engine` prints the list with the files that exist.

A line is a command on the key (`ConfigCacheIni.cpp`): `Key=V` replaces the first value (or adds one), `+Key=V` adds
unless present, `.Key=V` adds anyway, `-Key=V` removes that value, `!Key=` clears. A line starting with `;` is a
comment, a value in double quotes loses them. The Saved file first drops the keys it has, so a `+` there doesn't add
to the project's values. `config get` replays the commands for one key and prints each line that touched it.

`set` writes the project's `Config/Default<Type>.ini` (`--platform Windows` writes
`Config/Windows/WindowsEngine.ini`), replacing the plain `Key=` lines in that section or adding one, in the file's
encoding (Unreal writes some as UTF-16) and line endings. `unset` removes those lines, and the section if it is then
empty. Array lines (`+Key=`) are left alone; edit those files by hand.

## Console variables

A console variable can be set from several sections, each at a priority, and the highest priority wins, whatever the
file order (`IConsoleManager.h` `ECVF_SetBy*`, and the section table in `ConsoleManager.cpp`):

| Priority | Set by | Where |
|---|---|---|
| 2 | Scalability | `[<Group>@<level>]` in Scalability ini files, for the quality level in use |
| 4 | ProjectSetting | `[/Script/Engine.RendererSettings]` (and RendererOverride, Streaming, GarbageCollection, Network settings) in Engine |
| 5 | SystemSettingsIni | `[SystemSettings]` and `[ConsoleVariables]` in Engine |
| 7 | DeviceProfile | `+CVars=` in `[<Name> DeviceProfile]` sections, for the profile in use |
| 10 | ConsoleVariablesIni | `[Startup]` in the engine's own `Engine/Config/ConsoleVariables.ini`, for every project on that engine |

The command line, `ue.py exec` and code set them higher still. `config get r.X` lists every place, highest first, and
which one applies. `config set r.X V` writes the section Project Settings uses when the variable is already there (so
the editor's UI shows it), else `[SystemSettings]`; `--section` picks one.

## Warnings

`set` and `unset` print what they changed, what the type now resolves to, and a warning when the value won't take
effect as written:

- **A later file sets it:** a platform file, a user file, or the Saved file (a change made in the editor's UI). Remove
  the line there, or make the change in the editor.
- **A console variable is set at a higher priority:** a scalability value can't change a variable Project Settings or
  `[SystemSettings]` sets; a `[SystemSettings]` value loses to a device profile or the engine's `ConsoleVariables.ini`.
- **A section the engine doesn't read:** Scalability files are read only for `[<Group>@<level>]` sections and
  `[ScalabilitySettings]`; a section no other file of the type has is probably misspelled.
- **A running editor** read its ini files when it started: restart it (`ue.py editor restart`). For a console
  variable that isn't read-only, `ue.py exec "r.X V"` tries the value now.
- With the editor running (or `--live`): a console variable that is **read-only** after startup, and a settings class
  that reads **another ini type** than the one written.

`--live` asks the running editor through the UETKEditor plugin (`unreal.UETKConfigLibrary`): the values it loaded,
which priority last set a console variable, and which ini a `/Script/...` class reads. A loaded value that differs
from the files means they changed since the editor started.

Not modelled: plugins' own config files, `Restricted/` and `Platforms/` folders, `-ini:` command-line overrides,
`ConfigRedirects.ini`, and arrays of structs keyed with `@` and `*`.

## Checked on

UE 5.8.3 against a First Person template project (2026-12-09): `get`, `set`, `unset` and `list` on the template's
own settings (`GameDefaultMap` from `BaseEngine.ini` over the project's, the renderer settings, scalability levels),
each warning set off on purpose, and `DefaultEngine.ini` byte for byte the same after a set and an unset. With the
editor running, `--live` agreed with the files (`r.Shadow.Virtual.Enable` last set by ProjectSetting,
`r.ViewDistanceScale` 1 from Scalability at the Epic level), and `r.Nanite.ProjectEnabled` came back read-only. The
resolver follows the 5.8 source; 5.6 and 5.7 have the same layer list, commands and engine functions, but haven't been
run. The tests (`tests/test_config.py`) build a fake engine and project.

## What tripped up the first version

- **Live Coding blocks every build on the engine.** With another project's editor open on 5.8 with Live Coding on,
  building this project's plugin failed with "Unable to build while Live Coding is active". Close that editor first.
- **`unset` left an empty section** that `set` had added (`[SystemSettings]` with nothing under it). It now removes a
  section it empties, with the blank line before it, so a set and an unset leave the file as it was.
- **Replacing a key rewrote its spelling:** keys compare case-insensitively, and `set` wrote the name as typed
  (`a=` over `A=`). It keeps the file's spelling now.
