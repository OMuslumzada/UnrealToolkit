"""`ue.py perf tour`: a standalone game visits fixed views and measures each one.

`perf run` measures PIE, inside the editor. A tour starts the game on its own (`UnrealEditor.exe <project> <map>
-game`), so no editor shares the game thread or the GPU, and visits a list of views. In each it records the CSV
profiler and the frame times, runs ProfileGPU a few times (the GPU passes, a median per pass) and takes a
screenshot. The in-game half is
editor/perf_tour.py; this module writes its spec, starts the game, waits for it and condenses what it left:

    Saved/UnrealToolkit/perf/<label>.tour/   spec.json, results.json, game.log, shots/<view>.png
    Saved/UnrealToolkit/perf/<label>.json    the summary (`"kind": "tour"`), which `perf compare` and `perf list` read

Everything here except `run` works without the engine: the tests feed it a real ProfileGPU table.
"""
import json
import re
import shutil
import statistics
import subprocess
import time
from pathlib import Path

from . import perf, procs
from .project import ToolkitError, toolkit_path

MARKER = "UETK>>"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
HITCH_MS = 1000.0 / 30.0
# gpu_frames ProfileGPU captures per view, gpu_gap seconds apart (each dump must reach the log before the next).
DEFAULTS = {"warmup": 20.0, "settle": 4.0, "seconds": 6.0, "profile_wait": 3.0, "load_timeout": 180.0,
            "gpu_frames": 5.0, "gpu_gap": 1.0}
NOTES = {
    "build": "a -game run of the editor binary (Development, with editor-only code loaded): not Shipping numbers",
    "compare": "compare only tours run back to back: the same machine drifted by ~1.5 ms a view within an hour "
               "(a laptop warming up)",
}


# ----------------------------------------------------------------------------- views

def parse_views(data):
    """Checks a views spec and returns it as [{name, location, rotation}].

    `data` is a list (or {"views": [...]}) of views: {"name": "hall", "location": [x, y, z], "rotation": [pitch, yaw]}.
    `location` null (or left out) keeps the pawn where the game started it; a z of null stands it on the ground below
    (x, y). `rotation` null (or left out) keeps the view's direction."""
    if isinstance(data, dict):
        data = data.get("views")
    if not isinstance(data, list) or not data:
        raise ToolkitError('views: expected a non-empty list of {"name": ..., "location": [x, y, z], '
                           '"rotation": [pitch, yaw]}')
    views, seen = [], set()
    for i, view in enumerate(data):
        if not isinstance(view, dict):
            raise ToolkitError(f"views[{i}]: expected an object, got {view!r}")
        unknown = set(view) - {"name", "location", "rotation"}
        if unknown:
            raise ToolkitError(f"views[{i}]: unknown keys {sorted(unknown)}; a view has name, location, rotation")
        name = view.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ToolkitError(f"views[{i}]: name {name!r} must be letters, digits, '_', '-' or '.' "
                               "(it names the screenshot)")
        if name in seen:
            raise ToolkitError(f"views[{i}]: a view named {name!r} is already in the list")
        seen.add(name)
        location = view.get("location")
        if location is not None:
            if (not isinstance(location, list) or len(location) != 3
                    or not all(_number(v) for v in location[:2]) or not (location[2] is None or _number(location[2]))):
                raise ToolkitError(f"views[{i}] ({name}): location must be [x, y, z] in cm, z may be null "
                                   f"(stand on the ground), got {location!r}")
            location = [float(location[0]), float(location[1]), None if location[2] is None else float(location[2])]
        rotation = view.get("rotation")
        if rotation is not None:
            if not isinstance(rotation, list) or len(rotation) != 2 or not all(_number(v) for v in rotation):
                raise ToolkitError(f"views[{i}] ({name}): rotation must be [pitch, yaw] in degrees, got {rotation!r}")
            rotation = [float(rotation[0]), float(rotation[1])]
        views.append({"name": name, "location": location, "rotation": rotation})
    return views


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_views(path):
    if not path:
        return [{"name": "start", "location": None, "rotation": None}]
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise ToolkitError(f"cannot read the views file {path}: {e}")
    except ValueError as e:
        raise ToolkitError(f"the views file {path} is not JSON: {e}")
    return parse_views(data)


# ----------------------------------------------------------------------------- launching

def tour_dir(project, label):
    return perf.out_dir(project) / f"{label}.tour"


def parse_res(res):
    match = re.fullmatch(r"(\d+)x(\d+)", res or "")
    if not match:
        raise ToolkitError(f"--res {res!r}: expected WIDTHxHEIGHT, e.g. 1920x1080")
    return int(match.group(1)), int(match.group(2))


def make_spec(label, views, execs=(), shots=True, **timing):
    if not NAME_RE.match(label):
        raise ToolkitError(f"label {label!r}: use letters, digits, '_', '-' or '.' (it is passed on the game's "
                           "command line and names files)")
    for command in execs:
        if "," in command:
            raise ToolkitError(f"--exec {command!r}: the commands run through -ExecCmds, which splits at commas")
    spec = dict(DEFAULTS)
    spec.update({k: float(v) for k, v in timing.items() if v is not None})
    if spec["gpu_frames"] < 1 or spec["gpu_frames"] != int(spec["gpu_frames"]):
        raise ToolkitError(f"--gpu-frames {spec['gpu_frames']:g}: a whole number of ProfileGPU frames, 1 or more")
    spec.update({"label": label, "views": views, "exec": list(execs), "shots": bool(shots)})
    return spec


def cmdline(project, map_path, res, label, log_path, extra_args=()):
    """The game's command line. `py <file>` finds the .py itself, so a path with spaces is fine; a comma is not
    (-ExecCmds splits there)."""
    script = str(toolkit_path("editor/perf_tour.py")).replace("\\", "/")
    if "," in script:
        raise ToolkitError(f"the toolkit's path has a comma, which -ExecCmds would split at: {script}")
    width, height = parse_res(res)
    args = [str(project.editor_exe), str(project.uproject)]
    if map_path:
        args.append(map_path)
    args += ["-game", "-windowed", f"-ResX={width}", f"-ResY={height}", "-nosplash", f"-ExecCmds=py {script}",
             f"-UETKTour={label}", f"-abslog={log_path}"]
    return args + list(extra_args)


def run(project, label, views, map_path=None, res="1920x1080", execs=(), shots=True, extra_args=(),
        timeout=None, say=print, **timing):
    """Starts the tour, waits for the game to quit and returns the summary (saved as <label>.json)."""
    from . import net
    map_path = map_path or net.default_map(project)
    spec = make_spec(label, views, execs, shots, **timing)
    folder = tour_dir(project, label)
    if folder.exists():
        shutil.rmtree(folder)
    (folder / "shots").mkdir(parents=True)
    (folder / "spec.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    log_path = folder / "game.log"
    args = cmdline(project, map_path, res, label, str(log_path).replace("\\", "/"), extra_args)
    per_view = spec["settle"] + spec["seconds"] + (spec["gpu_frames"] - 1) * spec["gpu_gap"] + spec["profile_wait"]
    timeout = timeout or spec["load_timeout"] + spec["warmup"] + per_view * len(views) * 3 + 120
    say(f"tour {label}: {len(views)} view(s) of {map_path or 'the default map'} at {res}, about "
        f"{spec['warmup'] + per_view * len(views):.0f} s after the map loads (timeout {timeout:.0f} s)")
    started = time.time()
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        procs.kill_tree(process.pid)
        raise ToolkitError(f"the tour took longer than {timeout:.0f} s and was stopped; its log: {log_path}")
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    results_path = folder / "results.json"
    if not results_path.exists():
        raise ToolkitError(f"the game quit (exit code {process.returncode}) without writing results.json. "
                           + diagnose(log_text) + f" Its log: {log_path}")
    results = json.loads(results_path.read_text(encoding="utf-8"))
    notes = {"map": map_path, "res": res, "engine": project.engine_version, "exec": list(execs),
             "seconds": spec["seconds"], "settle": spec["settle"], "warmup": spec["warmup"],
             "gpu_frames": int(spec["gpu_frames"]),
             "took_s": round(time.time() - started, 1)}
    summary = summarize(results, log_text, label, notes)
    summary["dir"] = str(folder)
    return summary


def diagnose(log_text):
    """A guess at why the in-game script left no results, from the game's log."""
    if not log_text:
        return "It wrote no log either (did it start? -abslog needs a folder that exists)."
    if re.search(r"Command not recognized: py ", log_text):
        return ("The `py` command is unknown in the game: enable the Python Editor Script Plugin "
                "(`ue.py plugins install`).")
    errors = [line for line in log_text.splitlines() if MARKER in line and "Error" in line]
    if errors:
        return "The tour script failed: " + errors[-1].split(MARKER, 1)[-1].strip()
    if MARKER not in log_text:
        return "The tour script never ran (no UETK>> line in the log)."
    return "The tour started but did not finish (the game crashed or was closed?)."


# ----------------------------------------------------------------------------- parsing

def frame_stats(frame_ms, skip=0):
    """avg / median / p95 / max / fps / hitches (frames over 33.3 ms) of one view's frame times in ms."""
    values = sorted(frame_ms[skip:])
    if not values:
        return None
    pick = lambda q: values[min(len(values) - 1, int(round(q * (len(values) - 1))))]
    total = sum(values)
    return {"frames": len(values), "avg": round(total / len(values), 3), "median": pick(0.5), "p95": pick(0.95),
            "max": values[-1], "fps": round(1000.0 * len(values) / total, 1) if total else None,
            "hitches": sum(1 for v in values if v > HITCH_MS)}


_QUEUE_RE = re.compile(r"GPU Profile for Frame \d+ - (.+?) - GPU (\d+)")
_FRAME_RE = re.compile(r"- Frame Time\s*:\s*([\d.]+)\s*ms")
_MS_RE = re.compile(r"([\d.]+) ms\s*$")
_VIEW_RE = re.compile(re.escape(MARKER) + r" ProfileGPU view=(\S+)")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


def _log_message(line):
    """The message part of a log line ('[time][frame]LogRHI: Display: message' -> 'message')."""
    match = re.match(r"^(?:\[[^\]]*\]){0,2}\w+: (?:(?:Display|Warning|Error|Verbose|Log): )?(.*)$", line)
    return match.group(1) if match else line


def parse_profilegpu(lines):
    """{queue: {"frame_ms": x, "passes": [{"depth", "name", "path", "exclusive_ms", "inclusive_ms"}]}} from the
    lines of one ProfileGPU dump (UE 5.6+: a table per GPU queue, ┃-separated: exclusive columns, inclusive columns,
    then the event name indented 3 spaces a level). Queues with no recorded work are left out."""
    queues, queue, stack = {}, None, []
    for raw in lines:
        line = _log_message(raw.rstrip("\r\n"))
        match = _QUEUE_RE.search(line)
        if match:
            name = match.group(1) if match.group(2) == "0" else f"{match.group(1)} (GPU {match.group(2)})"
            queue = queues.setdefault(name, {"frame_ms": None, "passes": []})
            stack = []
            continue
        if queue is None:
            continue
        match = _FRAME_RE.search(line)
        if match and queue["frame_ms"] is None:
            queue["frame_ms"] = float(match.group(1))
            continue
        cells = line.split("┃")
        if len(cells) < 4:
            continue
        exclusive, inclusive = _MS_RE.search(cells[1].strip()), _MS_RE.search(cells[2].strip())
        if not (exclusive and inclusive):
            continue
        text = cells[3].rstrip()
        name = text.strip()
        depth = max(0, (len(text) - len(text.lstrip()) - 1) // 3)
        del stack[depth:]
        stack.append(name)
        queue["passes"].append({"depth": depth, "name": name, "path": " > ".join(stack),
                                "exclusive_ms": float(exclusive.group(1)), "inclusive_ms": float(inclusive.group(1))})
    return {name: q for name, q in queues.items() if q["passes"]}


def split_by_view(log_text):
    """{view: [[log lines], ...]}: one list per ProfileGPU capture of the view, from its marker to the next marker."""
    views, current = {}, None
    for line in log_text.splitlines():
        match = _VIEW_RE.search(line)
        if match:
            current = []
            views.setdefault(match.group(1), []).append(current)
            continue
        if MARKER in line:
            current = None
        elif current is not None:
            current.append(line)
    return views


def graphics_queue(queues):
    """The queue that draws the frame: 'Graphics 0' if there is one, else the one with the most time."""
    for name in queues:
        if name.startswith("Graphics"):
            return name
    return max(queues, key=lambda n: queues[n]["frame_ms"] or 0.0) if queues else None


def merge_captures(captures):
    """One pass tree from several ProfileGPU frames of a view (each {"frame_ms", "passes"} of one queue): each pass's
    exclusive and inclusive time is its median over the frames, 0 in a frame that didn't run it. Passes are matched by
    their path with the numbers in it ignored (as in pass_deltas); one name twice under the same parent is summed. A
    single frame varies by about a millisecond from pass to pass, the median of a few doesn't."""
    keys, info, values = [], {}, {}
    for capture in captures:
        sums = {}
        for p in capture["passes"]:
            key = _NUMBER_RE.sub("#", p["path"])
            exclusive, inclusive = sums.get(key, (0.0, 0.0))
            sums[key] = (exclusive + p["exclusive_ms"], inclusive + p["inclusive_ms"])
            if key not in info:
                info[key] = p
                keys.append(key)
        for key, value in sums.items():
            values.setdefault(key, []).append(value)
    # Depth first, children in the order first seen, so a pass only one frame ran still sits under its parent.
    children = {}
    for key in keys:
        parent = key.rpartition(" > ")[0]
        children.setdefault(parent if parent in info else None, []).append(key)
    passes, todo = [], list(reversed(children.get(None, [])))
    while todo:
        key = todo.pop()
        runs = values[key] + [(0.0, 0.0)] * (len(captures) - len(values[key]))
        p = info[key]
        passes.append({"depth": p["depth"], "name": p["name"], "path": p["path"],
                       "exclusive_ms": statistics.median(r[0] for r in runs),
                       "inclusive_ms": statistics.median(r[1] for r in runs)})
        todo.extend(reversed(children.get(key, [])))
    frames = [c["frame_ms"] for c in captures if c["frame_ms"] is not None]
    return {"frame_ms": statistics.median(frames) if frames else None, "frames_ms": frames, "passes": passes,
            "captures": len(captures)}


def summarize(results, log_text, label, notes=None):
    """The tour's summary from results.json (written in the game) and the game's log."""
    gpu_by_view = split_by_view(log_text)
    summary = {"kind": "tour", "label": label, "taken": time.strftime("%Y-%m-%d %H:%M:%S"),
               "notes": dict(notes or {}), "views": {}, "errors": list(results.get("errors") or [])}
    summary["notes"].update(NOTES)
    for name, view in results.get("views", {}).items():
        entry = {"location": view.get("location"), "shot": view.get("shot"), "csv": view.get("csv"),
                 "frame": frame_stats(view.get("frame_ms") or []), "stats": {}, "game_thread": {}, "gpu": None}
        if view.get("csv") and Path(view["csv"]).exists():
            csv_summary = perf.summarize(view["csv"], f"{label}/{name}")
            entry["stats"], entry["game_thread"] = csv_summary["stats"], csv_summary["game_thread"]
            # The CSV's own frame times, when it has them: the engine's, not the tour script's ticks.
            frame_ms = perf.parse_csv(view["csv"]).get("FrameTime")
            if frame_ms:
                entry["frame"] = frame_stats(frame_ms)
        captures = [q for q in (parse_profilegpu(lines) for lines in gpu_by_view.get(name, [])) if q]
        queue = graphics_queue(captures[0]) if captures else None
        if queue:
            merged = merge_captures([c[queue] for c in captures if queue in c])
            others = {n for c in captures for n in c if n != queue}
            entry["gpu"] = dict(merged, queue=queue, other_queues={
                n: statistics.median(c[n]["frame_ms"] or 0.0 for c in captures if n in c) for n in sorted(others)})
        summary["views"][name] = entry
    summary["frames"] = sum((v["frame"] or {}).get("frames", 0) for v in summary["views"].values())
    return summary


# ----------------------------------------------------------------------------- output

def _median(entry, stat):
    s = entry["stats"].get(stat)
    return s["median"] if s else None


def _fmt(value, width=8, digits=2):
    return f"{value:{width}.{digits}f}" if isinstance(value, (int, float)) else " " * (width - 1) + "-"


def heaviest_passes(entry, count=8):
    """The passes with the most exclusive time in one view's ProfileGPU frames (their medians)."""
    if not entry.get("gpu"):
        return []
    passes = [p for p in entry["gpu"]["passes"] if p["depth"] > 0]
    return sorted(passes, key=lambda p: -p["exclusive_ms"])[:count]


def format_summary(summary, top=8):
    notes = summary["notes"]
    lines = [f"tour {summary['label']}: {len(summary['views'])} view(s) of {notes.get('map') or 'the default map'} "
             f"at {notes.get('res', '?')}, UE {notes.get('engine', '?')}"]
    lines.append(f"  {'view':16} {'frames':>6} {'frame':>8} {'p95':>8} {'max':>8} {'hitch':>5} {'game':>8} "
                 f"{'render':>8} {'GPU':>8}")
    for name, entry in summary["views"].items():
        frame = entry["frame"] or {}
        lines.append(f"  {name[:16]:16} {frame.get('frames', 0):6d} {_fmt(frame.get('median'))} "
                     f"{_fmt(frame.get('p95'))} {_fmt(frame.get('max'))} {frame.get('hitches', 0):5d} "
                     f"{_fmt(_median(entry, 'GameThreadTime'))} {_fmt(_median(entry, 'RenderThreadTime'))} "
                     f"{_fmt(_median(entry, 'GPUTime'))}")
    lines.append("  (ms: frame times from the CSV profiler, median / p95 / max; hitch = frames over 33.3 ms; game, "
                 "render and GPU are CSV profiler medians)")
    for name, entry in summary["views"].items():
        gpu = entry.get("gpu")
        if not gpu:
            lines.append(f"  {name}: no ProfileGPU table found in the log")
            continue
        frames = gpu.get("captures", 1)
        what = f"median of {frames} ProfileGPU frames" if frames > 1 else "one ProfileGPU frame"
        lines.append(f"  {name}: GPU passes, most exclusive time ({gpu['queue']}, {what}, frame "
                     f"{_fmt(gpu['frame_ms'], 1).strip()} ms)")
        for p in heaviest_passes(entry, top):
            lines.append(f"    {p['exclusive_ms']:7.3f}  {p['name'][:90]}")
    for error in summary.get("errors") or []:
        lines.append("  error in the game: " + error.strip().splitlines()[-1])
    lines.append("  note: " + NOTES["build"])
    lines.append("  note: " + NOTES["compare"])
    return "\n".join(lines)


def format_compare(a, b, top=5):
    """Per view: frame, game thread and GPU medians side by side; then the GPU passes whose time moved most."""
    la, lb = a["label"][:10], b["label"][:10]
    lines = [f"{'view':16} {'median ms':12} {la:>10} {lb:>10} {'delta':>9} {'%':>7}"]
    common = [name for name in a["views"] if name in b["views"]]
    for name in common:
        va, vb = a["views"][name], b["views"][name]
        rows = [("frame", (va["frame"] or {}).get("median"), (vb["frame"] or {}).get("median"))]
        rows += [(label, _median(va, stat), _median(vb, stat))
                 for label, stat in (("game thread", "GameThreadTime"), ("render", "RenderThreadTime"),
                                     ("GPU", "GPUTime"))]
        for i, (label, x, y) in enumerate(rows):
            if x is None or y is None:
                continue
            pct = (y - x) / x * 100 if x else 0.0
            lines.append(f"{name[:16] if i == 0 else '':16} {label:12} {x:10.2f} {y:10.2f} {y - x:+9.2f} {pct:+6.1f}%")
        for path, x, y in pass_deltas(va, vb)[:top]:
            lines.append(f"{'':16}   {x:7.3f} -> {y:7.3f} ({y - x:+.3f})  {path.split(' > ')[-1][:70]}")
    missing = sorted(set(a["views"]) ^ set(b["views"]))
    if missing:
        lines.append("only in one of them: " + ", ".join(missing))
    lines.append("note: " + NOTES["compare"])
    return "\n".join(lines)


def pass_deltas(va, vb, min_ms=0.02):
    """[(path, ms in a, ms in b)] of the GPU passes of two views (median ProfileGPU times), largest change in exclusive time
    first. Passes are matched by their path from the root, so the same name under two parents stays apart, with the
    numbers in it ignored: 'Frame 3746 (CsvFrame 411)' and 'CullTiles 14 lights' change from run to run."""
    if not (va.get("gpu") and vb.get("gpu")):
        return []
    def by_path(entry):
        out = {}
        for p in entry["gpu"]["passes"]:
            key = _NUMBER_RE.sub("#", p["path"])
            out[key] = out.get(key, 0.0) + p["exclusive_ms"]
        return out
    pa, pb = by_path(va), by_path(vb)
    rows = [(path, pa.get(path, 0.0), pb.get(path, 0.0)) for path in set(pa) | set(pb)]
    rows = [r for r in rows if abs(r[2] - r[1]) >= min_ms]
    return sorted(rows, key=lambda r: -abs(r[2] - r[1]))
