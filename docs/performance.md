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
