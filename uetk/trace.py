"""`ue.py trace`: Unreal Insights traces of the editor, PIE or a game process, summarized on the command line.

`start` and `stop` (or `run`, for a few seconds of game time) record a .utrace file through TraceUtilLibrary, with
the channels asked for (`default`: cpu, gpu, frame, log, bookmark, region, screenshot). The span they measure is a
trace region named "uetk": starting a trace also sends the last few seconds of events the trace system had buffered
(its tail), and the region keeps those out of the numbers.

`summarize` runs Unreal Insights without a window (`-NoUI -AutoQuit`) to export the region's timing events of the
game thread, the render thread and the GPU queues (TimingInsights.ExportTimingEvents; its timer statistics export
mixes every GPU queue into any thread's numbers, so it isn't used). From those events, per thread: frame times
(median, p95, max), the timers with the most exclusive time per frame, and for the slowest game frames, where the
time went. Only frames entirely inside the region count. Traces, summaries and the last Insights log are in
Saved/UnrealToolkit/trace/.
"""
import csv
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .project import ToolkitError

REGION = "uetk"
# The top-level timer that is one frame, per thread; a thread without one uses its most common top-level timer.
FRAME_TIMERS = {"game": "FEngineLoop::Tick", "render": "Frame", "gpu": "Frame"}
# Unreal Insights thread name patterns (wildcards allowed) per summarized track.
TRACKS = (("game", "GameThread"), ("render", "RenderThread*"), ("gpu", "GPU*"))
LABELS = {"game": "game thread", "render": "render thread", "gpu": "GPU"}
# Timers that are a thread waiting for another (GameThreadWaitForTask, WaitForTasks, EventWait...): reported as
# the thread's waiting time, not among the work it does.
WAITING = re.compile(r"wait|sleep|stall|idle", re.I)

START = """
L = unreal.TraceUtilLibrary
if L.is_tracing():
    raise RuntimeError('a trace is already running (Unreal Insights live, -trace on the command line, or an earlier '
                       '`ue.py trace start`): `ue.py trace stop` ends it')
if not L.start_trace_to_file({path!r}, {channels!r}):
    raise RuntimeError('the trace did not start: TraceUtilLibrary.start_trace_to_file refused ' + {path!r})
L.trace_mark_region_start({region!r})
sorted(L.get_enabled_channels())
"""

STOP = """
L = unreal.TraceUtilLibrary
was_tracing = L.is_tracing()
if was_tracing:
    L.trace_mark_region_end({region!r})
    L.stop_tracing()
was_tracing
"""

RUN = """
L = unreal.TraceUtilLibrary
for _cmd in {execs!r}:
    ueh.console(_cmd, pie=True)
yield ueh.wait({settle!r})
if L.is_tracing():
    raise RuntimeError('a trace is already running (Unreal Insights live, -trace on the command line, or an earlier '
                       '`ue.py trace start`): `ue.py trace stop` ends it')
if not L.start_trace_to_file({path!r}, {channels!r}):
    raise RuntimeError('the trace did not start: TraceUtilLibrary.start_trace_to_file refused ' + {path!r})
_channels = sorted(L.get_enabled_channels())
L.trace_mark_region_start({region!r})
yield ueh.wait({seconds!r})
L.trace_mark_region_end({region!r})
L.stop_tracing()
_channels
"""


# ----------------------------------------------------------------------------- files

def out_dir(project):
    path = project.out_dir / "trace"
    path.mkdir(parents=True, exist_ok=True)
    return path


def trace_path(project, label):
    return out_dir(project) / f"{label}.utrace"


def resolve(project, label_or_path):
    """A label (Saved/UnrealToolkit/trace/<label>.utrace) or a .utrace path -> (label, path)."""
    path = Path(label_or_path)
    if path.suffix.lower() != ".utrace":
        path = trace_path(project, label_or_path)
    if not path.is_file():
        raise ToolkitError(f"No trace {path} (`ue.py trace list` shows the saved ones)")
    return path.stem, path


def active_file(project):
    """Where `trace start` notes the trace it started, for `trace stop` (one per editor or --instance)."""
    return out_dir(project) / f"_active-{project.instance or 'editor'}.json"


def wait_written(path, timeout=60, still=1.0):
    """Wait until the trace file exists and its size stops changing (the engine writes it on its own thread)."""
    deadline, last, since = time.time() + timeout, -1, time.time()
    while time.time() < deadline:
        size = path.stat().st_size if path.exists() else -1
        if size != last:
            last, since = size, time.time()
        elif size > 0 and time.time() - since >= still:
            return size
        time.sleep(0.2)
    raise ToolkitError(f"The trace file {path} was not finished after {timeout}s")


# ----------------------------------------------------------------------------- Unreal Insights

def insights_exe(project):
    exe = project.engine_dir / "Binaries/Win64/UnrealInsights.exe"
    if not exe.is_file():
        raise ToolkitError(f"Unreal Insights is not in this engine install ({exe})")
    return exe


def export_commands(folder, region):
    """The response-file lines for one Insights run. Paths use forward slashes: Insights parses the arguments with
    escapes, so a backslash path loses its backslashes (and Insights still says it exported the file)."""
    base = folder.as_posix()
    lines = [f'TimingInsights.ExportThreads "{base}/threads.csv"']
    for key, threads in TRACKS:
        name = f"{key}_{{region}}.csv" if region else f"{key}.csv"
        lines.append(f'TimingInsights.ExportTimingEvents "{base}/{name}" -threads={threads} '
                     f'-columns=ThreadId,TimerName,StartTime,EndTime,Depth' + (f" -region={region}" if region else ""))
    return lines


def run_insights(project, trace, folder, region, timeout=600):
    """Export with Unreal Insights into folder. Returns ({key: csv path}, threads csv, log text)."""
    rsp = folder / "export.rsp"
    rsp.write_text("\n".join(export_commands(folder, region)) + "\n", encoding="utf-8")
    log = folder / "insights.log"
    cmd = [str(insights_exe(project)), f"-OpenTraceFile={trace.as_posix()}", f"-ABSLOG={log.as_posix()}",
           "-AutoQuit", "-NoUI", f"-ExecOnAnalysisCompleteCmd=@={rsp.as_posix()}", "-log"]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolkitError(f"Unreal Insights took over {timeout}s on {trace}")
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    files = {key: folder / (f"{key}_{region}.csv" if region else f"{key}.csv") for key, _ in TRACKS}
    return {k: f for k, f in files.items() if f.is_file()}, folder / "threads.csv", text


def region_bounds(log_text, region=REGION):
    """(start, end) in seconds of the region Insights exported, from its log line
    `Exporting ... for region 'uetk' [422.497225 .. 425.503357]`, or None."""
    m = re.search(r"for region '%s' \[([\d.]+) \.\. ([\d.]+)\]" % re.escape(region), log_text)
    return (float(m.group(1)), float(m.group(2))) if m else None


def read_threads(path):
    """{thread id: name} from TimingInsights.ExportThreads (Id,Name,Group)."""
    if not path.is_file():
        return {}
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        return {row["Id"]: row["Name"] for row in csv.DictReader(f)}


# ----------------------------------------------------------------------------- analysis (no engine needed)

def read_events(path):
    """Yield (thread id, timer name, start, end, depth) from a TimingInsights.ExportTimingEvents CSV with the columns
    ThreadId,TimerName,StartTime,EndTime,Depth. Each thread's events come in start order, parents before children."""
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        rows = csv.reader(f)
        header = next(rows, None)
        if not header:
            return
        col = {name: i for i, name in enumerate(header)}
        tid, name, start, end, depth = (col[c] for c in ("ThreadId", "TimerName", "StartTime", "EndTime", "Depth"))
        for row in rows:
            if len(row) == len(header):
                yield row[tid], row[name], float(row[start]), float(row[end]), int(row[depth])


class Thread:
    """One thread's events, condensed: its frames (top-level events) and, per timer, calls, inclusive time (once
    per nesting: a timer inside itself isn't counted twice) and exclusive time (minus its children)."""

    def __init__(self, tid):
        self.tid, self.events = tid, 0
        self.frames = []        # (name, start, end) of each top-level event counted
        self.timers = {}        # name -> [calls, inclusive s, exclusive s]
        self._stack = []        # [name, start, end, children s]
        self._open = {}         # name -> how many times it is on the stack
        self._skip = False      # inside a top-level event that isn't entirely in the window

    def add(self, name, start, end, depth, window=None):
        while len(self._stack) > depth:
            self._close()
        if depth == 0:
            self._skip = window is not None and not (start >= window[0] and end <= window[1])
            if not self._skip:
                self.frames.append((name, start, end))
        if self._skip:
            return
        self.events += 1
        self._stack.append([name, start, end, 0.0])
        self._open[name] = self._open.get(name, 0) + 1

    def _close(self):
        name, start, end, children = self._stack.pop()
        self._open[name] -= 1
        duration = end - start
        stats = self.timers.setdefault(name, [0, 0.0, 0.0])
        stats[0] += 1
        stats[2] += max(0.0, duration - children)
        if not self._open[name]:
            stats[1] += duration
        if self._stack:
            self._stack[-1][3] += duration

    def finish(self):
        while self._stack:
            self._close()
        return self


def analyze(path, window=None):
    """{thread id: Thread} for one export file."""
    threads = {}
    for tid, name, start, end, depth in read_events(path):
        thread = threads.get(tid)
        if thread is None:
            thread = threads[tid] = Thread(tid)
        thread.add(name, start, end, depth, window)
    return {tid: t.finish() for tid, t in threads.items()}


def pick_thread(threads, names, key):
    """The thread to report for a track: the GPU's graphics queue, else the one with the most events."""
    if not threads:
        return None
    if key == "gpu":
        graphics = [t for t in threads.values() if "graphics" in names.get(t.tid, "").lower()]
        if graphics:
            return max(graphics, key=lambda t: t.events)
    return max(threads.values(), key=lambda t: t.events)


def frame_times(thread, key):
    """[(start, end)] of the thread's frames: the top-level events of its frame timer (FRAME_TIMERS), or of its most
    common top-level timer for a track without one. None when the frame timer isn't there: a render thread with
    no rendering (-nullrhi) has no Frame, only RHI housekeeping, and its "frames" would mean nothing."""
    wanted = FRAME_TIMERS.get(key)
    names = [f[0] for f in thread.frames]
    if wanted is None and names:
        wanted = max(set(names), key=names.count)
    frames = [(start, end) for name, start, end in thread.frames if name == wanted]
    return (frames or None), wanted


def stats(values):
    values = sorted(values)
    if not values:
        return None
    pick = lambda q: values[min(len(values) - 1, int(round(q * (len(values) - 1))))]
    return {"median": pick(0.5), "p95": pick(0.95), "max": values[-1]}


def ms(seconds):
    return round(seconds * 1000.0, 3)


def track_summary(thread, frames, frame_timer, thread_name, top):
    count = max(1, len(frames))
    ranked = sorted(thread.timers.items(), key=lambda kv: -kv[1][2])
    work = [kv for kv in ranked if not WAITING.search(kv[0])]
    waits = [kv for kv in ranked if WAITING.search(kv[0])]
    frame_stats = stats([end - start for start, end in frames])

    def row(name, calls, incl, excl):
        return {"name": name, "excl_ms": ms(excl / count), "incl_ms": ms(incl / count),
                "calls": round(calls / count, 2)}
    return {"thread": thread_name, "frame_timer": frame_timer, "frames": len(frames),
            "frame_ms": {k: ms(v) for k, v in frame_stats.items()} if frame_stats else None,
            "waiting_ms": ms(sum(excl for _, (_, _, excl) in waits) / count),
            "timers": [row(name, *values) for name, values in work[:top]],
            "waits": [row(name, *values) for name, values in waits[:4]]}


def frame_breakdown(path, tid, spans, top=6):
    """For each (start, end) top-level frame of thread tid: the chain of heaviest children (followed while one child
    holds at least half of its parent's time) and the timers with the most exclusive time inside that frame."""
    wanted = {start: i for i, (start, _) in enumerate(spans)}
    roots, excl = [None] * len(spans), [{} for _ in spans]
    stack, current = [], None   # stack of [name, start, end, children s, child nodes]

    def close():
        name, s, e, children, kids = node = stack.pop()
        excl[current][name] = excl[current].get(name, 0.0) + max(0.0, (e - s) - children)
        if stack:
            stack[-1][3] += e - s
            stack[-1][4].append(node)
        else:
            roots[current] = node

    for t, name, s, e, depth in read_events(path):
        if t != tid:
            continue
        while len(stack) > depth:
            close()
        if depth == 0:
            current = wanted.get(s)
        if current is not None:
            stack.append([name, s, e, 0.0, []])
    while stack:
        close()

    out = []
    for i, (start, end) in enumerate(spans):
        chain, node, last = [], roots[i], None
        while node and len(chain) < 10:
            chain.append({"name": node[0], "ms": ms(node[2] - node[1])})
            last = node
            heaviest = max(node[4], key=lambda k: k[2] - k[1], default=None)
            node = heaviest if heaviest and heaviest[2] - heaviest[1] >= 0.5 * (node[2] - node[1]) else None
        # where the time spread out: the heaviest children of the chain's last node, same names added up
        children = {}
        for kid in last[4] if last else []:
            children[kid[0]] = children.get(kid[0], 0.0) + kid[2] - kid[1]
        ranked = sorted(excl[i].items(), key=lambda kv: -kv[1])
        out.append({"start": start, "ms": ms(end - start), "chain": chain,
                    "children": [{"name": n, "ms": ms(v)}
                                 for n, v in sorted(children.items(), key=lambda kv: -kv[1])[:5]],
                    "excl": [{"name": n, "ms": ms(v)} for n, v in ranked if not WAITING.search(n)][:top],
                    "waiting_ms": ms(sum(v for n, v in ranked if WAITING.search(n)))})
    return out


def summarize_exports(files, threads_csv, log_text, label, trace, top=12, worst=3, notes=None):
    """The summary dict from Insights' exports (see `summarize`)."""
    window = region_bounds(log_text)
    names = read_threads(threads_csv)
    summary = {"label": label, "trace": str(trace), "taken": time.strftime("%Y-%m-%d %H:%M:%S"),
               "region": REGION if window else None, "seconds": round(window[1] - window[0], 3) if window else None,
               "notes": notes or {}, "tracks": {}, "slowest_game_frames": []}
    for key, _ in TRACKS:
        if key not in files:
            continue
        threads = analyze(files[key], window)
        thread = pick_thread(threads, names, key)
        frames, frame_timer = frame_times(thread, key) if thread else (None, None)
        if not frames:
            continue
        summary["tracks"][key] = track_summary(thread, frames, frame_timer, names.get(thread.tid, thread.tid), top)
        if key == "game":
            slowest = sorted(frames, key=lambda f: -(f[1] - f[0]))[:worst]
            breakdown = frame_breakdown(files[key], thread.tid, slowest)
            origin = window[0] if window else (frames[0][0] if frames else 0.0)
            for frame in breakdown:
                frame["at_s"] = round(frame.pop("start") - origin, 3)
            summary["slowest_game_frames"] = breakdown
    if not summary["tracks"]:
        raise ToolkitError("Unreal Insights exported no frames from %s (see %s)" % (trace, notes and notes.get("log")))
    return summary


def summarize(project, trace, label, top=12, worst=3, notes=None, keep=False):
    """Export trace's timing events with Unreal Insights and condense them; saves <label>.json beside the trace.
    keep: also keep Insights' CSV exports, in <label>.exports/."""
    folder = Path(tempfile.mkdtemp(prefix="uetk-trace-"))
    try:
        files, threads_csv, log_text = run_insights(project, trace, folder, REGION)
        if not files and "Unable to find any region" in log_text:  # a trace the toolkit didn't start: all of it
            files, threads_csv, log_text = run_insights(project, trace, folder, "")
        log = out_dir(project) / "insights.log"
        log.write_text(log_text, encoding="utf-8")
        if not files:
            raise ToolkitError(f"Unreal Insights exported nothing from {trace}; its log: {log}")
        summary = summarize_exports(files, threads_csv, log_text, label, trace, top, worst,
                                    dict(notes or {}, log=str(log)))
        if keep:
            exports = out_dir(project) / f"{label}.exports"
            shutil.rmtree(exports, ignore_errors=True)
            shutil.copytree(folder, exports)
            summary["exports"] = str(exports)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    (out_dir(project) / f"{label}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


# ----------------------------------------------------------------------------- text

def format_summary(summary):
    span = f"{summary['seconds']:.2f} s (region {summary['region']!r})" if summary.get("seconds") else "the whole trace"
    lines = [f"{summary['label']}: {span}  ({summary['trace']})",
             f"  {'':34} {'frames':>6} {'median':>8} {'p95':>8} {'max':>8} {'waiting':>8}  ms"]
    for key, track in summary["tracks"].items():
        f = track["frame_ms"] or {}
        name = f"{LABELS[key]} ({track['thread']})"
        lines.append(f"  {name:34} {track['frames']:6d} {f.get('median', 0):8.2f} {f.get('p95', 0):8.2f} "
                     f"{f.get('max', 0):8.2f} {track.get('waiting_ms', 0):8.2f}")
    for key, track in summary["tracks"].items():
        lines.append(f"  {LABELS[key]}, most exclusive time (ms per frame, calls per frame):")
        for t in track["timers"]:
            lines.append(f"    {t['name'][:60]:60} {t['excl_ms']:8.3f} {t['calls']:7.1f}")
    if summary["slowest_game_frames"]:
        lines.append("  slowest game frames:")
        for frame in summary["slowest_game_frames"]:
            chain = " > ".join(f"{n['name']} {n['ms']:.1f}" for n in frame["chain"])
            lines.append(f"    {frame['ms']:.2f} ms at +{frame['at_s']:.2f} s: {chain}")
            if frame.get("children"):
                lines.append("      in it: " + ", ".join(f"{c['name']} {c['ms']:.2f}" for c in frame["children"]))
            lines.append("      most exclusive: " + ", ".join(f"{e['name']} {e['ms']:.2f}" for e in frame["excl"])
                         + (f"; waiting {frame['waiting_ms']:.2f}" if frame.get("waiting_ms") else ""))
    for note in ("editor",):
        if summary.get("notes", {}).get(note):
            lines.append("  note: " + summary["notes"][note])
    return "\n".join(lines)
