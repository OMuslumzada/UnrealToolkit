# Changelog

## Unreleased

- **Gameplay tags:** `ue.py tags list|add|rename|remove|usage` lists every tag with the file, line or C++ that defines
  it, and changes them through the running editor (UETKEditor's `UETKTagsLibrary`, so its tag tree stays current) or
  in the ini files when none runs. `rename` leaves redirects; `remove` refuses while the asset registry shows packages
  that reference the tag, checking headless if no editor runs ([Gameplay tags](docs/tags.md)).
- **Project settings:** `ue.py config get|set|unset|list` reads the ini files the way the engine combines them (every
  layer from `Base.ini` to the Saved file, and the `+ - . !` array commands) and prints which file set a value. Console
  variables are listed by priority, from scalability to the engine's `ConsoleVariables.ini`. `set` writes the right
  section of `Default<Type>.ini`, keeping its encoding, and warns when a later file, a higher priority or a running
  editor keeps the value from applying; `--live` asks the editor (UETKEditor's `UETKConfigLibrary`)
  ([Project settings](docs/config.md)).
- **Diversion merge tool:** `scripts/dv_merge_tool.py` for `dv update --conflict_resolution merge-tool`: `git merge-file`
  with line endings normalised (CRLF against LF no longer conflicts as a whole), conflicts where both sides only added
  `#include` lines resolved by keeping both, anything else left with its markers ([Source control](docs/source-control.md)).
- **Performance tours:** `ue.py perf tour [LABEL] --map M --views views.json` starts the game standalone (`-game`, no
  editor sharing the frame), visits fixed views and records each one's frame times, CSV profiler medians, ProfileGPU
  pass tree and a screenshot; `perf compare` of two tours prints per-view deltas and the GPU passes that moved most
  ([Tours](docs/performance.md#tours-a-standalone-game-view-by-view), #27).
- **Traces:** `ue.py trace run|start|stop|summarize|list|open` records an Unreal Insights trace of the editor, PIE or
  a `ue.py net` game process and summarizes it without opening Insights: frame times and waiting per thread (game,
  render, GPU), the timers with the most exclusive time, and where the time went in the slowest game frames
  ([Traces](docs/performance.md#traces-which-timer-in-which-frame)).
- **Memory reports:** `ue.py mem run|summarize|compare|list` takes a `memreport -full` of the editor, PIE or a game
  process and summarizes it: process and system memory, UObjects by class, GPU resources by name and the largest,
  textures (by group, the largest, the uncompressed ones) and meshes ([Memory](docs/performance.md#memory-what-takes-it)).
- **Self-test:** `python scripts/selftest.py` makes a project from an engine template and runs every `ue.py` command
  against it (headless, in a windowed editor, in PIE, in a `ue.py net` session), checking exit codes, output and the
  files each step writes. A text and JSON report per run; `--stages`, `--list`, `--package`, `--fresh`.
- `perf tour` takes 5 ProfileGPU frames per view (`--gpu-frames`, a second apart) and keeps each GPU pass's
  median, so `perf compare`'s "passes that moved most" no longer lists the ~1 ms that lands on a different pass in
  each single frame.
- `ueh` imports in a `-game` process, which has no `EditorAssetLibrary`.
- `perf.parse_csv` reads a packaged game's `-csvCaptureFrames` capture, whose rows pass csv's 128 KB field limit.
- `bpdump` lists the components a Blueprint adds, and what each is attached to. The export now includes the
  construction script (`<name>.scs.t3d`), which belongs to the generated class, so the section was always empty.

## 0.2.0 (2026-11-24)

- Each GitHub release has the package's sdist and wheel attached (`pipx install <wheel URL>` works too), built by
  `.github/workflows/publish.yml`. The package metadata names its licence (MIT), Python versions and links.
- **For contributors:** issue templates (bug report, feature request) and a pull request template in `.github/`; a
  Code of Conduct; GitHub Discussions for questions and ideas; and starter tasks filed as issues (`good first issue`,
  `help wanted`, and `needs engine` for those that need Unreal Engine).
- **Menus and HUD** (`ue.py ui`): the widgets on screen in the running game (PIE or a `ue.py net` process) as a
  tree; click, type, set values and read text by label or name; wait for a widget in scenarios; open a widget.
  Widget Blueprints built from a spec and read back.
- `bpedit` gains `bound_event` (a widget's or component's event, as the editor's "+" buttons add it).
- **Spawning into the running game:** `ueh.spawn(..., world='game')` in PIE or a `ue.py net` process, with
  properties (expose-on-spawn variables) set before the construction script and BeginPlay; owner, attach, scale.
  `actors`, `actor` and `destroy` take `world='game'` too.
- `ue.py editor start` names a startup dialog after about 45 s instead of waiting out its timeout.
- **Validation:** `ue.py validate` / `editor/validate.py`: Data Validation, Blueprint compiles, broken references,
  redirectors, texture sizes, map check, and opt-in unused assets and naming rules. Settings and ignore rules in
  `.uetk/validate.json`, JSON output, exit code 1 on errors. `--fix-redirectors` fixes redirectors without the
  engine's dialog. New `UETKValidateLibrary` in the UETKEditor plugin, which now turns on Data Validation.
- `ueh.rename` rescans the asset registry first, so a referencer saved moments before isn't left pointing at the
  old name; `ueh.refresh_registry` does that rescan. `ueh.fix_redirectors` works again (it called an API Python
  doesn't have).
- `ue.py` puts back `/Game/...` arguments that Git Bash rewrote; `MSYS_NO_PATHCONV=1` is no longer needed.
- **Tests:** engine-free tests in `tests/` (`python -m unittest discover -s tests`) for `ue.py`'s helpers and
  parser, logs, snapshots and ini editing, plugin installs, project and engine discovery, and scenarios.
- GitHub Actions runs the tests on Windows and Linux with Python 3.10 and 3.13 on every push and pull request.
- `import ue` and the `uetk` modules work on Linux and macOS; the Windows-only parts (process discovery,
  launching, screenshots, `bridge install`) say so there instead of failing on import.
- `ue.py build`, `editor start|restart` and `py` warn when the project's copy of a toolkit plugin differs from the
  toolkit's (run `ue.py plugins install`, then `ue.py build`). That check, `plugins status` and `plugins install`
  ignore differences in line endings alone.
- `ue.py --version`.
- Installable with pipx: `pipx install git+https://github.com/zeagleee/UnrealToolkit` gives a `ue` command.
- Generated references: `docs/commands.md` (every command) and `docs/helpers.md` (every editor-side helper),
  written by `scripts/gen_docs.py`; CI fails when they are out of date.
- `docs/agents.md`: a block to paste into a project's `CLAUDE.md` or `AGENTS.md`, and the same text as a Claude Code
  skill (`skills/unreal-toolkit/`).
- **Docs:** the README's feature sections move to one page each in `docs/`, listed under its new "Guides": Materials, Enhanced Input, Menus and HUD; Spawning into the running game, Importing, Validating the project; VFX, Multiplayer sessions, Performance runs, Editing and Reviewing Blueprints, Offscreen renders.

## 0.1.0 (2026-11-24)

First public release. Windows, Unreal Engine 5.6–5.8.

- **Project and editor:** find a project's engine; build, Live Coding, package, automation tests; start, stop and
  restart the editor; Python in the live editor (`ue.py py`), scenarios that wait for the game, headless runs; logs and
  crash summaries; snapshots of save games; background-throttling control.
- **Play and test:** PIE control, forced key and mouse input through Enhanced Input's mappings, multiplayer sessions
  as separate server and client processes, CSV-profiler performance runs with A/B comparison.
- **Looking at things:** offscreen renders of level views, PIE cameras, actors, assets and UMG widgets, with
  post-process materials.
- **Blueprints:** every Blueprint as readable text (`bpdump`); graph editing (`bpedit`), including Enhanced Input action
  events and any graph node class.
- **Materials** (`ue.py mat`): materials from specs whose outputs are expressions, read back as the same spec;
  instances, material functions, compile errors, previews.
- **Enhanced Input** (`ue.py input`): actions and mapping contexts as specs, key mapping, contexts on Blueprints and on
  the running player.
- **Importing** (`ue.py import`): meshes, animations, textures and sounds, single files or folders, with presets;
  reimport of changed sources.
- **Niagara** (`ue.py vfx`): particle systems from presets or specs, offscreen previews, stack descriptions.
- **C++ editor plugins** (optional): UETKEditor (renders, Blueprint and material graphs, collision and LOD helpers, key
  list) and UETKVfx (Niagara).
