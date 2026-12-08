"""`ue.py tags`: a project's gameplay tags, where each comes from, and adding, renaming and removing them.

Where UE 5.8 gets tags (GameplayTagsManager.cpp, `ConstructGameplayTagTree`):

    Config/DefaultGameplayTags.ini   [/Script/GameplayTags.GameplayTagsSettings] +GameplayTagList=(Tag="A.B",DevComment="")
    Config/Tags/**/*.ini             [/Script/GameplayTags.GameplayTagsList]     the same lines, one file per source
    Plugins/*/Config/Tags/*.ini      a plugin's tag files, the same format
    C++                              UE_DEFINE_GAMEPLAY_TAG(Name, "A.B") and its _COMMENT / _STATIC forms
    tag tables                       DataTable assets listed in GameplayTagTableList (read only with --live)

A tag's parents exist implicitly ("A" for "A.B"). Renames leave a redirect, +GameplayTagRedirects=(OldTagName="A",
NewTagName="B"), so assets saved with the old name load the new one. Without an editor this module edits the ini files
in the format the editor writes; with one running, ue.py goes through the editor's own functions (UETKTagsLibrary), so
its tag tree stays current and a tag still referenced by assets isn't removed.
"""
import re
from pathlib import Path

from . import config
from .project import ToolkitError
from .state import _read_ini, _write_ini

SETTINGS = "/Script/GameplayTags.GameplayTagsSettings"
LIST = "/Script/GameplayTags.GameplayTagsList"
DEFAULT_INVALID = "\"',"
NATIVE_RE = re.compile(r'UE_DEFINE_GAMEPLAY_TAG(?:_COMMENT|_STATIC|_TYPED)?\s*\(\s*\w+\s*,\s*"([^"]+)"'
                       r'(?:\s*,\s*"((?:[^"\\]|\\.)*)")?')


# ----------------------------------------------------------------------------- reading

def parse_struct(text):
    """{field: value} of an ini struct value, `(Tag="A.B",DevComment="say \\"hi\\"")`; None if it isn't one."""
    text = text.strip()
    if not (text.startswith("(") and text.endswith(")")):
        return None
    fields, i, body = {}, 0, text[1:-1]
    while i < len(body):
        eq = body.find("=", i)
        if eq < 0:
            break
        name = body[i:eq].strip().lstrip(",").strip()
        i = eq + 1
        if i < len(body) and body[i] == '"':
            out, i = [], i + 1
            while i < len(body) and body[i] != '"':
                if body[i] == "\\" and i + 1 < len(body):
                    i += 1
                out.append(body[i])
                i += 1
            value, i = "".join(out), i + 1
        else:
            end = body.find(",", i)
            end = len(body) if end < 0 else end
            value, i = body[i:end].strip(), end
        fields[name] = value
        comma = body.find(",", i)
        i = len(body) if comma < 0 else comma + 1
    return fields


def _quoted(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def entry(tag, comment=""):
    """A tag list line as the editor writes it."""
    return f"+GameplayTagList=(Tag={_quoted(tag)},DevComment={_quoted(comment)})"


def redirect_entry(old, new):
    return f"+GameplayTagRedirects=(OldTagName={_quoted(old)},NewTagName={_quoted(new)})"


def tag_files(project):
    """[(kind, path, section)] of the ini files tags come from: the project's DefaultGameplayTags.ini, its Config/Tags
    files and its plugins' Config/Tags files."""
    root = Path(project.root)
    files = [("default", root / "Config/DefaultGameplayTags.ini", SETTINGS)]
    files += [("tags_ini", p, LIST) for p in sorted((root / "Config/Tags").rglob("*.ini"))]
    for plugin in sorted((root / "Plugins").glob("*/")) if (root / "Plugins").exists() else []:
        files += [("plugin", p, LIST) for p in sorted((plugin / "Config/Tags").rglob("*.ini"))]
    return files


def read_file(path, section):
    """(tags, redirects) of one tag file: [{"tag", "comment", "line"}], [{"old", "new", "line"}]. The lines are
    replayed as the engine would (a -GameplayTagList line removes, a ! clears)."""
    if not Path(path).exists():
        return [], []
    tags, redirects = [], []
    for sec, number, command, key, value in config.parse(config.read_lines(path)):
        if sec.casefold() != section.casefold():
            continue
        fields = parse_struct(value) or {}
        if key == "GameplayTagList":
            row = {"tag": fields.get("Tag", ""), "comment": fields.get("DevComment", ""), "line": number}
            if command in ("set", "add", "add_unique"):
                if command == "set":
                    tags.clear()
                if not (command == "add_unique" and any(t["tag"] == row["tag"] for t in tags)):
                    tags.append(row)
            elif command == "remove":
                tags = [t for t in tags if t["tag"] != row["tag"]]
            elif command == "clear":
                tags.clear()
        elif key == "GameplayTagRedirects" and command in ("set", "add", "add_unique"):
            redirects.append({"old": fields.get("OldTagName", ""), "new": fields.get("NewTagName", ""),
                              "line": number})
    return tags, redirects


def native_tags(project):
    """[{"tag", "comment", "file", "line"}] defined in the project's C++ (Source/ and Plugins/*/Source/)."""
    root, out = Path(project.root), []
    folders = [root / "Source"] + (sorted(root.glob("Plugins/*/Source")) if (root / "Plugins").exists() else [])
    for folder in folders:
        for path in sorted(folder.rglob("*.cpp")) if folder.exists() else []:
            text = path.read_text(encoding="utf-8", errors="replace")
            if "UE_DEFINE_GAMEPLAY_TAG" not in text:
                continue
            for m in NATIVE_RE.finditer(text):
                out.append({"tag": m.group(1), "comment": (m.group(2) or "").replace('\\"', '"'), "file": str(path),
                            "line": text.count("\n", 0, m.start()) + 1})
    return out


def settings(project):
    """The GameplayTagsSettings values that change what gets read, resolved through the GameplayTags ini layers."""
    def get(key, default):
        values = config.resolve(project, "GameplayTags", SETTINGS, key)["values"]
        return values if values else default
    return {"import_from_config": get("ImportTagsFromConfig", ["True"])[0].casefold() not in ("false", "0"),
            "invalid_characters": get("InvalidTagCharacters", [DEFAULT_INVALID])[0],
            "tables": get("GameplayTagTableList", [])}


def collect(project):
    """Every tag the files and C++ define: {"tags": {tag: {"comment", "sources": [{"kind", "file", "line"}],
    "explicit"}}, "redirects": [...], "settings": {...}}. Parents of explicit tags are added as implicit."""
    tags, redirects = {}, []
    for kind, path, section in tag_files(project):
        rows, reds = read_file(path, section)
        for row in rows:
            t = tags.setdefault(row["tag"], {"comment": "", "sources": [], "explicit": True})
            t["comment"] = t["comment"] or row["comment"]
            t["sources"].append({"kind": kind, "file": str(path), "line": row["line"]})
        redirects += [dict(r, file=str(path)) for r in reds]
    for row in native_tags(project):
        t = tags.setdefault(row["tag"], {"comment": "", "sources": [], "explicit": True})
        t["comment"] = t["comment"] or row["comment"]
        t["sources"].append({"kind": "native", "file": row["file"], "line": row["line"]})
    for tag in list(tags):
        parts = tag.split(".")
        for i in range(1, len(parts)):
            tags.setdefault(".".join(parts[:i]), {"comment": "", "sources": [], "explicit": False})
    return {"tags": dict(sorted(tags.items(), key=lambda kv: kv[0].casefold())), "redirects": redirects,
            "settings": settings(project)}


# ----------------------------------------------------------------------------- checks

def name_error(tag, invalid=DEFAULT_INVALID):
    """Why the engine would refuse this tag name (GameplayTagsManager.cpp, IsValidGameplayTagString), or None."""
    if not tag:
        return "a tag may not be empty"
    if tag[0] in ". " or tag[-1] in ". ":
        return "a tag may not begin or end with a period or a space"
    bad = sorted({c for c in tag if c in invalid + "\r\n\t"})
    if bad:
        return "a tag may not contain " + " ".join(repr(c) for c in bad)
    if ".." in tag:
        return "a tag may not have an empty part ('..')"
    return None


def _find(collected, tag):
    """The tag as the files spell it (tags compare case-insensitively), or None."""
    return next((t for t in collected["tags"] if t.casefold() == tag.casefold()), None)


# ----------------------------------------------------------------------------- writing (no editor)

def _edit(path, section, change):
    """Run change(lines, header, end) on a tag file's lines (header None when the section is missing) and write it
    back in its encoding and line endings."""
    lines, encoding, newline = _read_ini(Path(path)) if Path(path).exists() else ([], "utf-8", "\r\n")
    header, end = None, len(lines)
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if header is not None:
                end = i
                break
            if s[1:-1].casefold() == section.casefold():
                header = i
    result = change(lines, header, end)
    _write_ini(Path(path), lines, encoding, newline)
    return result


def _list_lines(lines, header, end, key):
    """Indexes of `+key=` lines in a section, with their parsed struct."""
    out = []
    for i in range(header + 1 if header is not None else 0, end if header is not None else 0):
        s = lines[i].strip()
        if s.startswith(f"+{key}=") or s.startswith(f".{key}="):
            out.append((i, parse_struct(s.split("=", 1)[1]) or {}))
    return out


def _insert_sorted(lines, header, end, section, key, line, sort_key):
    """Put line among the section's `+key=` lines in sorted order (the editor sorts its tag lists), else at the end of
    the section, adding the section if needed."""
    if header is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"[{section}]", line]
        return
    existing = _list_lines(lines, header, end, key)
    after = [i for i, fields in existing if sort_key(fields) <= sort_key(parse_struct(line.split("=", 1)[1]))]
    if after:
        lines.insert(after[-1] + 1, line)
    elif existing:
        lines.insert(existing[0][0], line)
    else:
        insert = end
        while insert > header + 1 and not lines[insert - 1].strip():
            insert -= 1
        lines.insert(insert, line)


def target_file(project, source=None):
    """Where a new tag goes: Config/DefaultGameplayTags.ini, or Config/Tags/<source>.ini."""
    root = Path(project.root)
    if not source:
        return root / "Config/DefaultGameplayTags.ini", SETTINGS
    name = source if source.endswith(".ini") else source + ".ini"
    return root / "Config/Tags" / name, LIST


def add(project, tag, comment="", source=None):
    """Add a tag to the ini files. Returns the file written."""
    collected = collect(project)
    error = name_error(tag, collected["settings"]["invalid_characters"])
    if error:
        raise ToolkitError(f"{tag!r}: {error}")
    same = _find(collected, tag)
    if same and collected["tags"][same]["explicit"]:
        raise ToolkitError(f"{same} already exists ({where(project, collected['tags'][same])})")
    path, section = target_file(project, source)
    _edit(path, section, lambda lines, header, end: _insert_sorted(
        lines, header, end, section, "GameplayTagList", entry(tag, comment), lambda f: f.get("Tag", "").casefold()))
    return path


def remove(project, tag):
    """Remove a tag's lines from the project's ini files. Returns [(file, lines removed)]; raises for a tag defined
    only in C++ or not at all."""
    collected = collect(project)
    name = _find(collected, tag)
    if not name or not collected["tags"][name]["explicit"]:
        raise ToolkitError(f"no tag {tag} in the ini files" + (" (it exists only as a parent of others)" if name
                                                                 else ""))
    info = collected["tags"][name]
    files = [s for s in info["sources"] if s["kind"] in ("default", "tags_ini")]
    if not files:
        raise ToolkitError(f"{name} is defined in {where(project, info)}: remove it there")
    done = []
    for path in sorted({s["file"] for s in files}):
        section = SETTINGS if Path(path).name == "DefaultGameplayTags.ini" and Path(path).parent.name == "Config" \
            else LIST

        def drop(lines, header, end):
            # The tag's lines, and redirects to it, which would otherwise point assets at a tag that's gone.
            hits = [i for i, f in _list_lines(lines, header, end, "GameplayTagList")
                    if f.get("Tag", "").casefold() == name.casefold()]
            hits += [i for i, f in _list_lines(lines, header, end, "GameplayTagRedirects")
                     if f.get("NewTagName", "").casefold() == name.casefold()]
            for i in sorted(hits, reverse=True):
                del lines[i]
            return len(hits)
        done.append((path, _edit(path, section, drop)))
    return done


def rename(project, old, new):
    """Rename a tag and its explicit children in the ini files, adding a redirect for each in the same file.
    Returns [(old, new, file)]."""
    collected = collect(project)
    error = name_error(new, collected["settings"]["invalid_characters"])
    if error:
        raise ToolkitError(f"{new!r}: {error}")
    name = _find(collected, old)
    if not name:
        raise ToolkitError(f"no tag {old}")
    clash = _find(collected, new)
    if clash and collected["tags"][clash]["explicit"]:
        raise ToolkitError(f"{clash} already exists ({where(project, collected['tags'][clash])})")
    moves = []
    for tag, info in collected["tags"].items():
        if not info["explicit"] or not (tag.casefold() == name.casefold()
                                        or tag.casefold().startswith(name.casefold() + ".")):
            continue
        if any(s["kind"] in ("native", "plugin") for s in info["sources"]):
            raise ToolkitError(f"{tag} is defined in {where(project, info)}, which this command doesn't edit")
        moves.append((tag, new + tag[len(name):], info))
    if not moves:
        raise ToolkitError(f"{name} exists only as a parent of other tags; rename those")
    done = []
    for tag, renamed, info in moves:
        for path in sorted({s["file"] for s in info["sources"]}):
            section = SETTINGS if Path(path).parent.name == "Config" else LIST

            def change(lines, header, end, tag=tag, renamed=renamed, section=section):
                hits = [(i, f) for i, f in _list_lines(lines, header, end, "GameplayTagList")
                        if f.get("Tag", "").casefold() == tag.casefold()]
                for i, f in reversed(hits):
                    del lines[i]
                end -= len(hits)
                comment = hits[0][1].get("DevComment", "") if hits else ""
                _insert_sorted(lines, header, end, section, "GameplayTagList", entry(renamed, comment),
                               lambda f: f.get("Tag", "").casefold())
                end += 1
                _insert_sorted(lines, header, end, section, "GameplayTagRedirects", redirect_entry(tag, renamed),
                               lambda f: f.get("OldTagName", "").casefold())
            _edit(path, section, change)
            done.append((tag, renamed, path))
    return done


def where(project, info):
    return ", ".join(f"{config.short_path(project, s['file'])}:{s['line']}" for s in info["sources"]) or "implicitly"


# ----------------------------------------------------------------------------- the editor (UETKTagsLibrary)

def live_code(action, **kw):
    """Python for the bridge: list, usage, add, rename or remove through the running editor."""
    call = {
        "list": "_lib.list_tags()",
        "usage": f"_lib.tag_referencers({kw.get('tag', '')!r})",
        "add": f"_lib.add_tag({kw.get('tag', '')!r}, {kw.get('comment', '')!r}, {kw.get('source', '')!r})",
        "rename": f"_lib.rename_tag({kw.get('old', '')!r}, {kw.get('new', '')!r})",
        "remove": f"_lib.remove_tag({kw.get('tag', '')!r})",
    }[action]
    return f"import json\n_lib = unreal.UETKTagsLibrary\njson.loads({call})"


# ----------------------------------------------------------------------------- output

def format_list(project, collected, prefix=None):
    lines = []
    for tag, info in collected["tags"].items():
        if prefix and not (tag.casefold() == prefix.casefold() or tag.casefold().startswith(prefix.casefold() + ".")):
            continue
        depth = tag.count(".")
        location = where(project, info) if info["explicit"] else "(implicit: a parent)"
        comment = f"  # {info['comment']}" if info["comment"] else ""
        lines.append(f"{'  ' * depth}{tag.rsplit('.', 1)[-1]:<{max(8, 32 - 2 * depth)}} {tag:40} {location}{comment}")
    explicit = sum(1 for i in collected["tags"].values() if i["explicit"])
    lines.append(f"{explicit} tag(s), {len(collected['tags']) - explicit} implicit parent(s), "
                 f"{len(collected['redirects'])} redirect(s)")
    s = collected["settings"]
    if not s["import_from_config"]:
        lines.append("warning: ImportTagsFromConfig is False: the engine ignores the tags in ini files")
    if s["tables"]:
        lines.append(f"note: {len(s['tables'])} tag table(s) not read from disk ({', '.join(s['tables'])}); "
                     "`--live` includes them")
    return lines
