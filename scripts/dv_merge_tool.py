"""Text merge tool for Diversion: `dv update --conflict_resolution merge-tool` (also `dv merge`).

Register it once per machine (the pattern picks the files it handles):

    dv merge-tool add --name uetk-text --pattern "\\.(h|hpp|cpp|cs|ini|py|md|txt|json)$" \\
        --cmd "python <toolkit>/scripts/dv_merge_tool.py $ANCESTOR $CURRENT $INCOMING $RESULT"
    dv merge-tool -l                  # list the configured tools
    dv merge-tool -d uetk-text        # remove it

It runs `git merge-file` on the three versions with their line endings normalised to LF, so a file saved with CRLF on
one side and LF on the other no longer conflicts as a whole. The result gets the current file's line endings back.

- A clean merge writes the result and exits 0.
- A conflict whose every hunk is a block of `#include` lines on both sides (two people adding includes at the same
  place) is resolved by keeping both blocks, incoming first; exit 0.
- Any other conflict is written with its conflict markers and the tool exits 1, so dv leaves the file open for a
  manual merge.
- Exit 2 when it can't merge at all (missing file, no git); then nothing is written.

Standard library only; needs git on PATH. See docs/source-control.md.
"""
import os
import re
import subprocess
import sys
import tempfile

LABELS = ("current", "ancestor", "incoming")

# One conflict hunk: <<<<<<< current / [||||||| ancestor (diff3 style)] / ======= / >>>>>>> incoming.
HUNK = re.compile(
    rb"^<<<<<<<[^\n]*\n(?P<current>.*?)(?:^\|\|\|\|\|\|\|[^\n]*\n.*?)?^=======\n(?P<incoming>.*?)^>>>>>>>[^\n]*\n",
    re.S | re.M,
)


def to_lf(data):
    """The bytes with CRLF line endings turned into LF."""
    return data.replace(b"\r\n", b"\n")


def uses_crlf(data):
    """True when the file's line endings are mostly CRLF."""
    crlf = data.count(b"\r\n")
    return crlf > 0 and crlf >= data.count(b"\n") - crlf


def only_includes(block):
    """True when the block has at least one line and every non-blank line is an #include."""
    lines = [line.strip() for line in block.split(b"\n") if line.strip()]
    return bool(lines) and all(line.startswith(b"#include") for line in lines)


def resolve_includes(merged):
    """Resolve the #include-only hunks of a merge-file result. Returns (bytes, number of hunks left)."""
    left = 0

    def resolve(match):
        nonlocal left
        current, incoming = match.group("current"), match.group("incoming")
        if only_includes(current) and only_includes(incoming):
            return incoming + current
        left += 1
        return match.group(0)

    return HUNK.sub(resolve, merged), left


def git_merge_file(ancestor, current, incoming):
    """Three-way merge of LF bytes with `git merge-file -p`. Returns (merged bytes, conflict count)."""
    with tempfile.TemporaryDirectory(prefix="dv-merge-") as tmp:
        paths = []
        for name, data in zip(LABELS, (current, ancestor, incoming)):
            path = os.path.join(tmp, name)
            with open(path, "wb") as f:
                f.write(data)
            paths.append(path)
        labels = [arg for name in LABELS for arg in ("-L", name)]
        try:
            run = subprocess.run(
                ["git", "-c", "merge.conflictStyle=merge", "merge-file", "-p", *labels, *paths],
                capture_output=True,
            )
        except FileNotFoundError:
            raise RuntimeError("git is not on PATH; the merge tool runs `git merge-file`") from None
    # merge-file exits with the number of conflicts (capped at 127), negative or above 127 on an error.
    if run.returncode < 0 or run.returncode > 127:
        raise RuntimeError("git merge-file failed: " + run.stderr.decode(errors="replace").strip())
    return run.stdout, run.returncode


def merge(ancestor, current, incoming):
    """Merge three versions of a text file (bytes). Returns (result bytes, conflict hunks left)."""
    merged, conflicts = git_merge_file(to_lf(ancestor), to_lf(current), to_lf(incoming))
    left = 0
    if conflicts:
        merged, left = resolve_includes(merged)
    if uses_crlf(current):
        merged = merged.replace(b"\n", b"\r\n")
    return merged, left


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 4:
        print("usage: dv_merge_tool.py ANCESTOR CURRENT INCOMING RESULT", file=sys.stderr)
        return 2
    ancestor_path, current_path, incoming_path, result_path = argv
    try:
        versions = []
        for path in (ancestor_path, current_path, incoming_path):
            with open(path, "rb") as f:
                versions.append(f.read())
        result, left = merge(*versions)
    except (OSError, RuntimeError) as e:
        print(f"dv_merge_tool: {e}", file=sys.stderr)
        return 2
    with open(result_path, "wb") as f:
        f.write(result)
    name = os.path.basename(current_path)
    if left:
        print(f"{name}: {left} conflict(s) left with markers; merge them by hand")
        return 1
    print(f"{name}: merged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
