# Test fixtures

Real files from Unreal Engine, for the tests that run without it. All of them but `perf/tour/` come from a project
made by `scripts/selftest.py` (UE 5.8.3, First Person template, `UETKSelfTest58`) on Windows, on 2026-11-28. They
are kept byte for byte as the engine and the toolkit wrote them, CRLF line ends included (`.gitattributes` turns
off Git's line-ending conversion here), apart from the scrubbing noted below.

## `perf/capture.csv`

A CSV profiler capture: `ue.py perf run selftest-base --seconds 2 --settle 1` during the self-test's PIE stage, in
the template's `Lvl_FirstPerson`, with the editor in front and not throttled. It is what `uetk/perf.py`'s
`parse_csv` and `summarize` read: 156 frames after the first 5 are dropped.

- The profiler adds columns while it records, so the rows get longer (314, 315, then 316 cells), and the full header
  is written again as the last `EVENTS` row. The line after it is the `[key],value` metadata.
- Scrubbed: `[loginid]` (a per-machine Epic id) is all zeros, and `[commandline]` has the project file's name in
  place of its local path. Engine version, OS, CPU and GPU are left as they were.

## `perf/tour/`

A `ue.py perf tour` of a project made by `scripts/selftest.py --engine 5.6` (UE 5.6.1, First Person template,
`UETKSelfTest56`, `Lvl_FirstPerson`) on Windows, on 2026-11-29: two views, `start` and `back` (`"rotation": [0,
180]`), at 1280x720 with `--warmup 10`. It is what `uetk/tour.py`'s `split_by_view`, `parse_profilegpu`,
`summarize` and `format_compare` read.

- `game.log`: the tour's own lines (`UETK>> ...`) and the `LogRHI` lines of the two `ProfileGPU` dumps after its
  markers (a table per GPU queue: Copy with no work, Compute, Graphics), as the engine wrote them; the rest of the
  log (about 9000 lines) is left out, and the lines end in LF. Scrubbed: the local path before `Saved/` in the last
  line is `<Project>`.
- `results.json`: what `editor/perf_tour.py` wrote, with each view's frame times cut to the first 120, `csv` set to
  null (the CSVs aren't kept: `perf/capture.csv` covers them) and the screenshot paths scrubbed the same way.

## `bpdump/`

`raw/` is the export `ue.py bpdump /Game/SelfTest` wrote (`ueh.export_blueprints`); `txt/` is what
`uetk/bpdump.py` condensed it into (`python uetk/bpdump.py raw txt`). Each Blueprint has its own `.t3d`, its class
default object (`.cdo.t3d`), its parent class's (`.parent.t3d`) and, for actors, its construction script
(`.scs.t3d`).

- `BP_BpdumpSample`: made by [`bpdump/make_sample.py`](bpdump/make_sample.py) to hold one of each thing `bpdump`
  condenses: variables (instance editable, replicated, an array), a component and its bound event, a function with
  an input and an output, a custom event, a Server RPC, Sequence, ForEachLoop, Cast, nested pure calls, two exec
  paths that join (`→ goto`), and a node nothing reaches.
- `WBP_SelfTest`: the self-test's widget (`ue.py ui create` from a spec, then `bpedit`): a widget tree and a
  button's bound event.
- `IA_SelfTest`, `IMC_SelfTest`: an input action and mapping context, which `bpdump` lists as data assets.

All of it is made by the toolkit, not copied from Epic's templates. Nothing needed scrubbing: the exports hold
`/Game/...` asset paths and engine class names, no local paths.

## Making them again

Run `python scripts/selftest.py` (it leaves the project in `<temp>/uetk-selftest/UETKSelfTest58`), then, from that
project folder with the editor open (`ue.py editor start`):

```
ue.py py -f <toolkit>/tests/fixtures/bpdump/make_sample.py
ue.py bpdump /Game/SelfTest --out <folder>
```

Copy the files listed above from `<folder>/raw` and run `python uetk/bpdump.py` on them for `txt/`. For the capture,
copy the first of the two newest files in `Saved/Profiling/CSV/` (the self-test's `selftest-base` run) and scrub the
two metadata fields.
