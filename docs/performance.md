# Performance runs

`ue.py perf run [LABEL]` profiles the running game (PIE, or a `ue.py net` instance with `--instance`). It:

1. runs any `--exec` console commands;
2. waits `--settle` seconds;
3. records the CSV profiler for `--seconds` of game time;
4. summarizes the file: median, p95 and max of frame, game thread, render thread, RHI thread and GPU time, draw calls
   and primitives, plus the game thread's heaviest exclusive categories.

The summary is saved under `Saved/UnrealToolkit/perf/<label>.json`.

```
ue.py perf run base
ue.py perf run no-shadows --exec "r.ShadowQuality 0"     # cvars stay set: put them back afterwards
ue.py perf compare base no-shadows                        # medians side by side with delta and %
ue.py perf list
```

- Measure A and B in the same PIE session, with the editor started `--no-throttle` (or in front). The baseline
  drifts between sessions, and a throttled editor runs at about 3 fps; a run that slow is flagged.
- `--stats Physics Net` adds CSV columns by substring.
- Checked on the template project (2026-11-23): 50% screen percentage took 27% off GPU time, and `r.ShadowQuality 0`
  took 16% off GPU time and 24 draw calls.
- In that background PIE editor, `RenderThreadTime` (and its critical path) was 0 in every frame; the summary says so
  when it happens.

- **A scripted test's own cost:** Python registered with `register_slate_post_tick_callback` (a scripted driver, input
  injection, a collector) runs inside `Slate::Tick (Time and Widgets)` and shows up as that timer's exclusive time,
  in PIE and in a game process with the bridge. A per-frame Python driver added about 4 ms of game thread while the
  game's own work for the same action was about 0.3 ms (UE 5.8, 2026-12-08). Before blaming an action for its game
  thread, trace it and subtract `Slate::Tick`'s growth; or measure it played by hand.
- **A packaged game** has no bridge: start it with `-csvCaptureFrames=N` (the capture starts at boot; drop the load's
  frames) and the map on the command line. From Git Bash, set `MSYS_NO_PATHCONV=1`, or `/Game/...` becomes a
  Windows path and the game dies at start. `perf.parse_csv` reads these captures (their rows pass csv's 128 KB default
  field limit).

## Tours: a standalone game, view by view

`perf run` measures PIE, where the editor shares the game thread and the GPU. `ue.py perf tour [LABEL]` starts the
game on its own (`UnrealEditor.exe <project> <map> -game -windowed`), at a real resolution, and visits a list of
views. In each view it:

1. moves the player's pawn there and turns the view (or leaves it where the game started it);
2. waits `--settle` seconds (4), then records the CSV profiler and the frame times for `--seconds` (6);
3. runs `ProfileGPU` `--gpu-frames` times (5), a second apart, reads the pass tree of the graphics queue out of the
   game's log for each, and keeps each pass's median;
4. takes a screenshot (`HighResShot`), so you can see what was measured.

Before the first view it waits `--warmup` seconds (20) after the map loads, for streaming and shader compiles, then
turns off v-sync and the frame cap and runs the `--exec` commands. The game quits by itself when the tour is done.

```
ue.py perf tour base --map /Game/Maps/Main --views views.json
ue.py perf tour half --map /Game/Maps/Main --views views.json --exec "r.ScreenPercentage 50"
ue.py perf compare base half        # per view: frame, game, render, GPU medians; the GPU passes that moved most
```

`views.json` lists the views; a view without `location` is where the player starts, a `z` of `null` stands the pawn
on the ground below `x, y`, and `rotation` is `[pitch, yaw]`:

```json
[
  {"name": "start"},
  {"name": "back", "rotation": [0, 180]},
  {"name": "yard", "location": [2400, -300, null], "rotation": [-5, 90]}
]
```

```
tour base2: 2 view(s) of /Game/FirstPerson/Lvl_FirstPerson at 1280x720, UE 5.6.1 (CL 44394996)
  view             frames    frame      p95      max hitch     game   render      GPU
  start              1102     5.41     6.11     9.92     0     3.42     5.43     4.95
  back                954     5.84     8.97    26.04     0     3.44     5.71     5.30
  (ms: frame times from the CSV profiler, median / p95 / max; hitch = frames over 33.3 ms; game, render and GPU are CSV profiler medians)
  start: GPU passes, most exclusive time (Graphics 0, frame 4.61 ms)
      0.874  VolumetricCloud
      0.639  TemporalSuperResolution(sg.AntiAliasingQuality=3) 1280x720 -> 1280x720
      0.351  LumenReflections
      ...
  note: a -game run of the editor binary (Development, with editor-only code loaded): not Shipping numbers
  note: compare only tours run back to back: the same machine drifted by ~1.5 ms a view within an hour (a laptop warming up)
```

`perf compare` of two tours (here `--exec "r.ScreenPercentage 50"` against the one above):

```
view             median ms         base2       half     delta       %
back             frame              5.84       8.83     +3.00  +51.3%
                 game thread        3.44       2.97     -0.48  -13.9%
                 render             5.71       5.03     -0.68  -11.9%
                 GPU                5.30       3.86     -1.44  -27.2%
                     1.112 ->   0.507 (-0.605)  VolumetricCloud
                     0.576 ->   0.000 (-0.576)  Capture Volumetric Cloud Face=#
                     0.640 ->   0.400 (-0.240)  TemporalSuperResolution(sg.AntiAliasingQuality=#) #x# -> #x#
```

Passes are matched by their path from the root with the numbers in it ignored (`#`), since frame numbers and counts
in pass names change from run to run. In this run the frame got slower while the game thread, render thread and GPU
all got faster: on a laptop GPU, a lighter load can drop the clocks. Read the thread and GPU medians, not only the
frame.

- **Where things go.** The summary is `Saved/UnrealToolkit/perf/<label>.json` (`"kind": "tour"`, next to `perf run`'s,
  so `perf list` and `perf compare` read both kinds). `Saved/UnrealToolkit/perf/<label>.tour/` holds the spec the
  game read, its `results.json` (raw frame times per view), the game's log (`game.log`, with every ProfileGPU table)
  and `shots/<view>.png`. Each view's CSV stays in `Saved/Profiling/CSV/`.
- **Tour or trace.** A tour says how heavy each place is, and which GPU passes make it so, in a process with no
  editor in it. When one view's frame is slow on the CPU, `ue.py trace` ([below](#traces-which-timer-in-which-frame))
  says which timers take the time and what ran in the slowest frames.
- **Needs** the Python Editor Script Plugin enabled in the project (the in-game half, `editor/perf_tour.py`, runs
  through the `py` console command; `ue.py plugins install` turns it on), and a pawn the game spawns for the player.
  `--args` passes more command-line arguments to the game (`-dx11`, `-NoSound`, ...).
- Checked on UE 5.6.1 against a First Person template project (2026-11-29), and on a UE 5.6 game for a few weeks
  before that as project scripts; and on UE 5.8.3 against a First Person template project (2026-12-08): two views at
  1920x1080, back to back, with a trace of each run, and once from a toolkit folder whose path has a space. 5.8 reads
  the same ProfileGPU table (its queue is "Graphics pipeline 0"). Not yet on 5.7; if a version changes the table, the
  summary says "no ProfileGPU table found" for each view and the frame times still work.

### What tripped up the first version

- **Compare only tours run back to back.** On a laptop, every view got about 1.5 ms slower within an hour as the
  machine warmed up: a baseline from the morning says nothing about a change in the afternoon. Run A, B, A again if
  the change is small. The output says so.
- **Let each view settle.** Right after a teleport, streaming, Lumen's caches and the virtual shadow map pages catch
  up for a second or two, and the first frames are slower. Hence `--settle` before each view and `--warmup` before
  the first.
- **A `-game` run of the editor binary is not Shipping.** It is a Development build with the editor's modules loaded
  (and the Python plugin running the tour): CPU numbers in particular are higher than in a packaged game. Use it to
  compare views and changes, not as the game's final frame rate. The output says so.
- **ProfileGPU opens a window.** Outside the editor, `ProfileGPU` opens the GPU Visualizer as a Slate window, which
  then draws every frame: the template's second view measured 8.93 ms instead of 5.84, with a "SlateUI Title = ...
  Visualizer" pass in its tree. The tour sets `r.ProfileGPU.ShowUI 0`.
- **ProfileGPU is one frame.** A single frame's pass tree makes a pass that varies (a capture every few frames, a
  cache update) look heavier or lighter than it is. On UE 5.8 (an RTX laptop GPU, 2026-12-08) about 1.25 ms landed on
  a different pass in each run (`ClearBuffer(...)` 1.26 ms in one run and 0.003 ms in the next, `CloudView` 0 then
  1.45 ms) while the GPU medians moved under 2%, so `perf compare`'s "passes that moved most" were mostly that. The
  tour now takes `--gpu-frames` ProfileGPU frames (5) a second apart and keeps each pass's median (0 in a frame that
  didn't run it): a pass that ran in one frame of five drops out, one that ran in most stays. The frames are a second
  apart because each dump has to reach the log before the next marker. `--gpu-frames 1` gives the single frame. On UE 5.6.1
  (First Person template, two views, two tours back to back, 2026-12-09) the passes' total change between the tours
  was 1.65-2.79 ms in the `start` view for single frames and 0.85 ms for the medians of five; in `back`, 0.79-1.58 ms
  and 0.76 ms. `VolumetricCloud` still moved 0.3-0.5 ms in the medians: the cloud pass itself varies from frame to
  frame there.
- **The tour's own Python runs every frame.** It is a Slate post-tick callback, so its time is counted in the game
  thread (`Slate::Tick` in a trace). Finding the player controller with `unreal.ObjectIterator` every frame cost 4.45
  ms of game thread per frame on UE 5.8, and the summary's game thread read 7.6 ms where the game's own was 3.5. The
  tour now finds the world once and does next to nothing per frame while it measures, and frame times come from the
  CSV profiler, not from the script's ticks.
- **Commas.** The tour runs through `-ExecCmds`, which splits at commas, so an `--exec` command or a toolkit path
  with a comma is refused before the game starts.

## Traces: which timer, in which frame

`perf run` gives medians. `ue.py trace` records an Unreal Insights trace and reads it back without opening Insights,
so it can say which timers take the time on each thread and what ran in the slowest frames.

```
ue.py trace run walk --seconds 3                  # PIE (or --instance server): settle, trace 3 s, summarize
ue.py trace start menu; ...; ue.py trace stop     # around anything, in the editor or a game; stop summarizes
ue.py trace summarize walk --top 20 --frames 5    # again, from the saved trace (or any .utrace path)
ue.py trace list
ue.py trace open walk                             # the trace in Unreal Insights' window
```

```
walk: 3.00 s (region 'uetk')
                                     frames   median      p95      max  waiting  ms
  game thread (GameThread)              281    10.22    12.09    13.03     4.24
  render thread (RenderThread 0)        280    10.44    12.91    15.38     4.70
  GPU (GPU0-Graphics0)                  281    10.23    12.42    13.53     0.00
  game thread, most exclusive time (ms per frame, calls per frame):
    Slate::Prepass                                                  0.964     1.0
    ...
  GPU, most exclusive time (ms per frame, calls per frame):
    VolumetricCloud                                                 1.993     1.0
    TemporalSuperResolution(sg.AntiAliasingQuality=%d%s) %dx%d -    1.669     1.0
    ...
  slowest game frames:
    13.03 ms at +0.00 s: FEngineLoop::Tick 13.0 > Frame 13.0
      in it: Sync_RenderingThread 6.03, Tick_Engine 3.73, Slate::Tick (Time and Widgets) 2.25, ...
      most exclusive: Slate::Prepass 0.82, Slate_PaintSlowPath 0.75, ...; waiting 7.00
```

- **Reading it.** Per thread: frame times, and the time the thread spent waiting for another (timers named Wait,
  Sleep, Stall or Idle; they are left out of the lists below it). Above, both CPU threads wait about 4 ms a frame
  while the GPU is busy all 10 ms: the frame is GPU-bound, and the GPU list says on what. A slowest frame follows
  its heaviest child while one holds at least half of its parent's time, then lists what it spread into.
- **What is measured.** Traces go to `Saved/UnrealToolkit/trace/<label>.utrace` with the engine's default channels
  (cpu, gpu, frame, log, bookmark, region...; `--channels default,memory` adds more). The measured span is a trace
  region named `uetk`: starting a trace also sends the few seconds the engine had buffered before it, and only frames
  entirely inside the region count. A trace the toolkit didn't start (one from `-trace`, say) is summarized whole.
- **Size.** The default channels write about 15 MB a second, so trace a few seconds, not minutes.
- **Where.** In the editor, the game thread also runs the editor (Slate, editor ticks), as with `perf run`, and the
  summary says so. A `ue.py net` game process (`--instance server`) has none of it; its server runs without
  rendering, so only the game thread is reported there.
- **How.** `summarize` runs `UnrealInsights.exe -NoUI -AutoQuit` with `TimingInsights.ExportTimingEvents` for the game
  thread, the render thread and the GPU queues (a few seconds for a 3-second trace), then condenses the CSVs in
  Python (`--keep` keeps them in `<label>.exports/`). Insights' own timer statistics export isn't used: it adds every
  GPU queue's timers to whichever thread is asked for. Its last log is `Saved/UnrealToolkit/trace/insights.log`.
- Checked on UE 5.8.3 against a First Person template project (2026-11-28): PIE, the editor without PIE, and a
  `ue.py net` listen server.

## Memory: what takes it

`ue.py mem run [LABEL]` asks the running game (PIE, a `ue.py net` instance with `--instance`, or the editor world
without PIE) for `memreport -full`, waits for the engine to write it (a frame or two later), keeps a copy in
`Saved/UnrealToolkit/mem/<label>.memreport` and summarizes it.

```
ue.py mem run pie                                 # a second or two
ue.py --instance server mem run server
ue.py mem compare pie server                      # the headline numbers side by side
ue.py mem summarize D:/Reports/device.memreport   # a report from anywhere (a device, a packaged game)
ue.py mem list
```

```
pie: WindowsEditor Development, 15.03 Seconds after start
  process: 3763 MB physical (peak 3963), 8615 MB virtual; system: 13197 of 16094 MB used
  objects: 51888, 81.6 MB, their resources 93.0 MB
    class                                      count  objects MB  resources MB
    Texture2D                                    160        0.21         34.10
    ...
  GPU resources: 4052 MB resident, 4703 MB transient
    by name: Shadow 1285, Lumen 1241, Nanite 533, VirtualTexture 64.0, GPUScene 32.8, ...
    largest: Nanite.StreamingManager.ClusterPageData 528, Shadow.Virtual.PhysicalPagePool 512 x2, ...
  textures: 173, 60.5 MB in memory (104 MB on disk)
    by group: World 38.2, UI 12.1, Skybox 3.6, Character 2.8, ...
    /Engine/MapTemplates/Sky/DaylightAmbientCubemap                          16.06 MB    512x512 PF_FloatRGBA  uncompressed
    ...
    uncompressed: 78 textures, 47.5 MB in memory
  static meshes: 44, 4.4 MB of resources; largest: EditorShaderBall 1.67, ...
```

- **What each part is.** Process and system memory (`Mem FromReport`); UObjects by class, with the memory of the
  objects and of their resources (`obj list -resourcesizesort`); GPU resources by name prefix and the largest ones
  (`rhi.DumpResourceMemory`, `rhi.dumpresourcememory summary name=...`; "x2" is the same resource for two views, the
  editor's and PIE's); textures by group, the largest in memory and the uncompressed ones (`ListTextures`); static and
  skeletal meshes by resource size.
- **Compare resident GPU memory, not transient.** Transient memory is the render graph's pool for the frame: two
  reports a second apart differed by 25% there and by under 0.5% everywhere else.
- **In the editor** the report counts the editor's own objects, meshes and textures (editor gizmos, Slate fonts,
  thumbnails) and the editor viewport's GPU resources; the summary says so. A `ue.py net` game process has none of
  them.
- Checked on UE 5.8.3 against a First Person template project (2026-11-28): PIE and a `ue.py net` listen server.
