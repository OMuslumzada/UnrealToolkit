"""`ue.py mem`: a memory report (`memreport -full`) of the editor, PIE or a game process, summarized.

`run` asks the running game (PIE, or a `ue.py net` instance with --instance; the editor world without PIE) for a
memory report, waits for the engine to write it (MemReportDeferred, a frame or two later), copies it to
Saved/UnrealToolkit/mem/<label>.memreport and summarizes it: process and system memory, UObjects by class, GPU
resources by category and the largest of them, textures (by group, the largest, the uncompressed ones) and meshes.
`summarize` reads any .memreport (one from a device, say), and `compare` puts two summaries side by side.

A report is a run of console commands, each between `MemReport: Begin command "..."` and `End command "..."`
([MemReportFullCommands] in BaseEngine.ini). Sections a report doesn't have are left out of the summary.
"""
import json
import re
import shutil
import time
from pathlib import Path

from .project import ToolkitError

SCENARIO = """
import glob, os
_dir = os.path.join(unreal.Paths.convert_relative_path_to_full(unreal.Paths.profiling_dir()), 'MemReports')
_find = lambda: set(glob.glob(os.path.join(_dir, '**', '*.memreport'), recursive=True))
_before = _find()
ueh.console({command!r}, pie=True)
_new = yield ueh.until(lambda: sorted(_find() - _before, key=os.path.getmtime) or None, timeout=180,
                       message='the memory report to be written')
_path = _new[-1]
_size = [-1]
def _settled():
    size = os.path.getsize(_path)
    done, _size[0] = size == _size[0] and size > 0, size
    return done
yield ueh.until(_settled, timeout=120, interval=0.5, message='the memory report to finish')
_path
"""

NUM = r"-?\d+(?:\.\d+)?"


def out_dir(project):
    path = project.out_dir / "mem"
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve(project, label_or_path):
    """A label (Saved/UnrealToolkit/mem/<label>.memreport) or a .memreport path -> (label, path)."""
    path = Path(label_or_path)
    if path.suffix.lower() != ".memreport":
        path = out_dir(project) / f"{label_or_path}.memreport"
    if not path.is_file():
        raise ToolkitError(f"No memory report {path} (`ue.py mem list` shows the saved ones)")
    return path.stem, path


def load(project, label):
    path = Path(label) if label.endswith(".json") else out_dir(project) / f"{label}.json"
    if not path.is_file():
        raise ToolkitError(f"No summary {path} (`ue.py mem list` shows the saved ones)")
    return json.loads(path.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------- parsing (no engine needed)

def sections(text):
    """(header {key: value}, {command: [lines]}) of a memreport."""
    header, found, current = {}, {}, None
    for line in text.splitlines():
        m = re.match(r'MemReport: (Begin|End) command "(.*)"\s*$', line)
        if m:
            current = m.group(2) if m.group(1) == "Begin" else None
            if current is not None:
                found.setdefault(current, [])
            continue
        if current is not None:
            found[current].append(line)
        elif not found and ": " in line:
            key, value = line.split(": ", 1)
            header[key.strip()] = value.strip()
    return header, found


def section(found, *commands):
    """The lines of the first of these commands the report has (case-insensitive), or []."""
    lower = {k.lower(): v for k, v in found.items()}
    for command in commands:
        if command.lower() in lower:
            return lower[command.lower()]
    return []


def platform(lines):
    """Process and system memory (MB) from `Mem FromReport`."""
    out = {}
    for key, pattern in (("process_physical", r"^Process Physical Memory: (%s) MB used, (%s) MB peak" % (NUM, NUM)),
                         ("process_virtual", r"^Process Virtual Memory: (%s) MB used, (%s) MB peak" % (NUM, NUM))):
        m = next((re.match(pattern, l.strip()) for l in lines if re.match(pattern, l.strip())), None)
        if m:
            out[key] = {"used": float(m.group(1)), "peak": float(m.group(2))}
    for line in lines:
        m = re.match(r"^Physical Memory: (%s) MB used,\s+(%s) MB free, (%s) MB total" % (NUM, NUM, NUM), line.strip())
        if m:
            out["system_physical"] = {"used": float(m.group(1)), "free": float(m.group(2)), "total": float(m.group(3))}
    return out


def obj_list(lines):
    """Rows and totals of an `obj list` section: {"rows": [{"name", "count"?, "kb", "res_kb"}], "total": {...}}.
    The rows are the objects (Object column) or, for a class summary table, the classes (Class, Count)."""
    rows, columns, total = [], None, None
    for line in lines:
        tokens = line.split()
        if not tokens:
            continue
        if tokens[0] in ("Class", "Object") and "NumKB" in tokens:
            columns = tokens
            continue
        m = re.match(r"^(\d+) Objects \(Total: (%s)M / Max: (%s)M / Res: (%s)M" % (NUM, NUM, NUM), line.strip())
        if m:
            total = {"objects": int(m.group(1)), "mb": float(m.group(2)), "res_mb": float(m.group(4))}
            continue
        if not columns:
            continue
        numbers = len(columns) - 1
        values = tokens[-numbers:]
        if len(tokens) <= numbers or not all(re.fullmatch(NUM, v) for v in values):
            continue
        row = dict(zip(columns[1:], (float(v) for v in values)))
        name = " ".join(tokens[:-numbers])
        entry = {"name": name, "kb": row.get("NumKB", 0.0), "res_kb": row.get("ResExcKB", 0.0)}
        if "Count" in row:
            entry["count"] = int(row["Count"])
        if columns[0] == "Object" or "Count" in row:
            rows.append(entry)
    return {"rows": rows, "total": total}


def objects_by_class(lines):
    """The class summary rows of `obj list` (only the rows with a Count)."""
    parsed = obj_list(lines)
    return {"rows": [r for r in parsed["rows"] if "count" in r], "total": parsed["total"]}


def objects(lines):
    """The object rows of `obj list class=X` (the ones without a Count), largest resource first."""
    parsed = obj_list(lines)
    rows = [r for r in parsed["rows"] if "count" not in r]
    for r in rows:  # "StaticMesh /Engine/X/SM_A.SM_A" -> "/Engine/X/SM_A"
        r["name"] = r["name"].split(" ", 1)[-1].split(".")[0]
    return {"rows": sorted(rows, key=lambda r: -r["res_kb"]), "total": parsed["total"]}


def gpu_resources(lines):
    """`rhi.DumpResourceMemory`: the largest resources (name, type, MB) and the totals."""
    out = {"largest": []}
    for line in lines:
        m = re.match(r"^Name: (.*) - Type: (\w+) - Size: (%s) MB" % NUM, line.strip())
        if m:
            out["largest"].append({"name": m.group(1), "type": m.group(2), "mb": float(m.group(3))})
        for key, label in (("total_mb", "Total tracked resource size"), ("resident_mb", "Non-Transient"),
                           ("transient_mb", "Transient")):
            m = re.match(r"^%s: (%s) MB" % (label, NUM), line.strip())
            if m:
                out[key] = float(m.group(1))
    return out


def gpu_categories(found):
    """{category: MB} from the `rhi.dumpresourcememory summary name=X` (or Type=X) sections."""
    out = {}
    for command, lines in found.items():
        m = re.match(r"rhi\.dumpresourcememory summary (?:name|type)=(\S+)$", command, re.I)
        if not m:
            continue
        for line in lines:
            s = re.search(r"Size: (%s)/(%s) MB" % (NUM, NUM), line)
            if s:
                out[m.group(1)] = float(s.group(1))
    return out


def textures(lines):
    """A `ListTextures` section: rows {name, mb (in memory), disk_mb, size, format, group, uncompressed}, totals per
    group and overall."""
    rows, groups, total = [], {}, None
    for line in lines:
        line = line.strip()
        m = re.match(r"^(\d+)x(\d+) \((\d+) KB, -?\d+\), (\d+)x(\d+) \((\d+) KB\), (.*)$", line)
        if m:
            rest = [p.strip() for p in m.group(7).split(", ")]
            if len(rest) >= 3:
                rows.append({"name": rest[2].split(".")[0], "size": f"{m.group(4)}x{m.group(5)}",
                             "mb": int(m.group(6)) / 1024.0, "disk_mb": int(m.group(3)) / 1024.0,
                             "format": rest[0], "group": rest[1].replace("TEXTUREGROUP_", ""),
                             "uncompressed": len(rest) >= 9 and rest[8] == "YES"})
            continue
        m = re.match(r"^Total TEXTUREGROUP_(\w+) size: InMem= (%s) MB\s+OnDisk= (%s) MB" % (NUM, NUM), line)
        if m:
            groups[m.group(1)] = float(m.group(2))
            continue
        m = re.match(r"^Total size: InMem= (%s) MB\s+OnDisk= (%s) MB\s+Count=(\d+)" % (NUM, NUM), line)
        if m:
            total = {"mb": float(m.group(1)), "disk_mb": float(m.group(2)), "count": int(m.group(3))}
    return {"rows": sorted(rows, key=lambda r: -r["mb"]), "groups": groups, "total": total}


def summarize_text(text, label, source, top=10, notes=None):
    """The summary dict of a memreport's text."""
    header, found = sections(text)
    if not found:
        raise ToolkitError(f"{source} has no `MemReport: Begin command` sections: not a memory report?")
    summary = {"label": label, "report": str(source), "taken": time.strftime("%Y-%m-%d %H:%M:%S"),
               "device": header.get("Device Name"), "config": header.get("Config"),
               "time_since_boot": header.get("Time Since Boot"), "notes": notes or {}}
    summary["memory"] = platform(section(found, "Mem FromReport"))

    classes = objects_by_class(section(found, "obj list -resourcesizesort"))
    if classes["rows"] or classes["total"]:
        ranked = sorted(classes["rows"], key=lambda r: -(r["res_kb"] + r["kb"]))[:top]
        summary["objects"] = {"total": classes["total"],
                              "classes": [{"name": r["name"], "count": r["count"], "mb": round(r["kb"] / 1024, 2),
                                           "res_mb": round(r["res_kb"] / 1024, 2)} for r in ranked],
                              "most_numerous": [{"name": r["name"], "count": r["count"]} for r in
                                                sorted(classes["rows"], key=lambda r: -r["count"])[:top]]}

    gpu = gpu_resources(section(found, "rhi.DumpResourceMemory"))
    categories = gpu_categories(found)
    if gpu.get("total_mb") is not None or categories:
        merged = {}  # the same resource per view (editor and PIE viewports): one line with a count
        for r in gpu["largest"]:
            key = (r["name"], r["type"], r["mb"])
            merged[key] = merged.get(key, 0) + 1
        summary["gpu"] = {"total_mb": gpu.get("total_mb"), "resident_mb": gpu.get("resident_mb"),
                          "transient_mb": gpu.get("transient_mb"),
                          "categories": dict(sorted(((k, v) for k, v in categories.items() if v > 0),
                                                    key=lambda kv: -kv[1])),
                          "largest": [{"name": n, "type": t, "mb": mb, "count": c}
                                      for (n, t, mb), c in list(merged.items())[:top]]}

    tex = textures(section(found, "ListTextures") or section(found, "listtextures nonvt"))
    if tex["rows"] or tex["total"]:
        uncompressed = textures(section(found, "listtextures uncompressed"))
        summary["textures"] = {"total": tex["total"],
                               "groups": dict(sorted(((k, v) for k, v in tex["groups"].items() if v > 0),
                                                     key=lambda kv: -kv[1])),
                               "largest": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items()}
                                           for r in tex["rows"][:top]],
                               "uncompressed": uncompressed["total"]}

    for key, command in (("static_meshes", "obj list class=StaticMesh -resourcesizesort"),
                         ("skeletal_meshes", "obj list class=SkeletalMesh -resourcesizesort")):
        meshes = objects(section(found, command))
        if meshes["rows"] or meshes["total"]:
            summary[key] = {"total": meshes["total"],
                            "largest": [{"name": r["name"], "res_mb": round(r["res_kb"] / 1024, 2)}
                                        for r in meshes["rows"][:top]]}
    return summary


def summarize(project, report, label, top=10, notes=None):
    """Copy a .memreport into Saved/UnrealToolkit/mem/<label>.memreport (unless it's there), summarize it and save
    <label>.json beside it."""
    folder = out_dir(project)
    kept = folder / f"{label}.memreport"
    if Path(report).resolve() != kept.resolve():
        shutil.copyfile(report, kept)
    text = kept.read_text(encoding="utf-8", errors="replace")
    summary = summarize_text(text, label, kept, top, notes)
    (folder / f"{label}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


# ----------------------------------------------------------------------------- text

def _mb(value):
    return "?" if value is None else (f"{value:.0f}" if value >= 100 else f"{value:.1f}")


def format_summary(s):
    lines = [f"{s['label']}: {s.get('device') or '?'} {s.get('config') or ''}, {s.get('time_since_boot') or '?'} "
             f"after start  ({s['report']})"]
    m = s.get("memory", {})
    if m.get("process_physical"):
        p = m["process_physical"]
        line = f"  process: {_mb(p['used'])} MB physical (peak {_mb(p['peak'])})"
        if m.get("process_virtual"):
            line += f", {_mb(m['process_virtual']['used'])} MB virtual"
        if m.get("system_physical"):
            sp = m["system_physical"]
            line += f"; system: {_mb(sp['used'])} of {_mb(sp['total'])} MB used"
        lines.append(line)
    o = s.get("objects")
    if o:
        t = o["total"] or {}
        lines.append(f"  objects: {t.get('objects', '?')}, {_mb(t.get('mb'))} MB, "
                     f"their resources {_mb(t.get('res_mb'))} MB")
        lines.append(f"    {'class':40} {'count':>7} {'objects MB':>11} {'resources MB':>13}")
        for c in o["classes"]:
            lines.append(f"    {c['name'][:40]:40} {c['count']:7d} {c['mb']:11.2f} {c['res_mb']:13.2f}")
        lines.append("    most numerous: " + ", ".join(f"{c['name']} {c['count']}" for c in o["most_numerous"][:6]))
    g = s.get("gpu")
    if g:
        lines.append(f"  GPU resources: {_mb(g.get('resident_mb'))} MB resident, {_mb(g.get('transient_mb'))} MB "
                     f"transient")
        if g["categories"]:
            lines.append("    by name: " + ", ".join(f"{k} {_mb(v)}" for k, v in g["categories"].items()))
        if g["largest"]:
            lines.append("    largest: " + ", ".join(f"{r['name']} {_mb(r['mb'])}"
                                               + (f" x{r['count']}" if r["count"] > 1 else "") for r in g["largest"]))
    t = s.get("textures")
    if t:
        total = t["total"] or {}
        lines.append(f"  textures: {total.get('count', '?')}, {_mb(total.get('mb'))} MB in memory "
                     f"({_mb(total.get('disk_mb'))} MB on disk)")
        if t["groups"]:
            lines.append("    by group: " + ", ".join(f"{k} {_mb(v)}" for k, v in list(t["groups"].items())[:8]))
        for r in t["largest"]:
            lines.append(f"    {r['name'][:70]:70} {r['mb']:7.2f} MB  {r['size']:>9} {r['format']}"
                         + ("  uncompressed" if r.get("uncompressed") else ""))
        u = t.get("uncompressed")
        if u and u.get("count"):
            lines.append(f"    uncompressed: {u['count']} textures, {_mb(u['mb'])} MB in memory")
    for key, title in (("static_meshes", "static meshes"), ("skeletal_meshes", "skeletal meshes")):
        meshes = s.get(key)
        if meshes:
            total = meshes["total"] or {}
            largest = ", ".join(f"{r['name'].rsplit('/', 1)[-1]} {r['res_mb']:.2f}" for r in meshes["largest"][:6])
            lines.append(f"  {title}: {total.get('objects', '?')}, {_mb(total.get('res_mb'))} MB of resources; "
                         f"largest: {largest}")
    if s.get("notes", {}).get("editor"):
        lines.append("  note: " + s["notes"]["editor"])
    return "\n".join(lines)


def headline(s):
    """A few numbers to compare: {name: MB}."""
    out = {}
    m = s.get("memory", {})
    if m.get("process_physical"):
        out["process physical"] = m["process_physical"]["used"]
    if s.get("objects") and s["objects"].get("total"):
        out["objects"] = s["objects"]["total"]["mb"]
        out["object resources"] = s["objects"]["total"]["res_mb"]
    if s.get("gpu"):
        out["GPU resident"] = s["gpu"].get("resident_mb")
        out["GPU transient"] = s["gpu"].get("transient_mb")
        for k, v in s["gpu"]["categories"].items():
            out[f"GPU {k}"] = v
    if s.get("textures") and s["textures"].get("total"):
        out["textures"] = s["textures"]["total"]["mb"]
    for key in ("static_meshes", "skeletal_meshes"):
        if s.get(key) and s[key].get("total"):
            out[key.replace("_", " ")] = s[key]["total"]["res_mb"]
    return {k: v for k, v in out.items() if v is not None}


def format_compare(a, b):
    ha, hb = headline(a), headline(b)
    lines = [f"{'MB':28} {a['label'][:12]:>12} {b['label'][:12]:>12} {'delta':>10} {'%':>7}"]
    for name in list(ha) + [n for n in hb if n not in ha]:
        x, y = ha.get(name), hb.get(name)
        if x is None or y is None:
            lines.append(f"{name:28} {_mb(x):>12} {_mb(y):>12}")
            continue
        pct = (y - x) / x * 100 if x else 0.0
        lines.append(f"{name:28} {x:12.1f} {y:12.1f} {y - x:+10.1f} {pct:+6.1f}%")
    return "\n".join(lines)
