"""Text merge tool for Diversion: `dv update --conflict_resolution merge-tool` (also `dv merge`).

Register it once per machine (the pattern picks the files it handles):

    dv merge-tool add --name uetk-text --pattern "\\.(h|hpp|cpp|cs|ini|py|md|txt|json)$" \\
        --cmd 'python <toolkit>/scripts/dv_merge_tool.py $ANCESTOR $CURRENT $INCOMING $RESULT'
    dv merge-tool -l                  # list the configured tools
    dv merge-tool -d uetk-text        # remove it

The single quotes keep the shell from expanding $ANCESTOR and the others; dv fills them in.

It runs `git merge-file` on the three versions with their line endings normalised to LF, so a file saved with CRLF on
one side and LF on the other no longer conflicts as a whole. The result gets the current file's line endings back.

- A clean merge writes the result and exits 0.
- A conflict in which both sides only added `#include` lines (two people adding includes at the same place) is
  resolved by keeping both blocks, incoming first, each line once; exit 0. If either side removed or changed an
  include the ancestor had, the conflict is left for a person.
- Any other conflict is written with its conflict markers (diff3 style, with the ancestor's lines) and the tool exits
  1, so dv leaves the file open for a manual merge.
- Exit 2 when it can't merge at all (missing file, no git); then nothing is written.

Standard library only; needs git on PATH. See docs/source-control.md.
"""
import os
import re
import subprocess
import sys
import tempfile

LABELS = ("current", "ancestor", "incoming")

# One conflict hunk: <<<<<<< current / ||||||| ancestor (diff3 style) / ======= / >>>>>>> incoming.
HUNK = re.compile(
    rb"^<<<<<<<[^\n]*\n(?P<current>.*?)(?:^\|\|\|\|\|\|\|[^\n]*\n(?P<ancestor>.*?))?^=======\n(?P<incoming>.*?)"
    rb"^>>>>>>>[^\n]*\n",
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


def block_lines(block):
    """The block's lines, each ending in a newline."""
    return [line if line.endswith(b"\n") else line + b"\n" for line in block.splitlines(keepends=True)]


def keep_both(ancestor, current, incoming):
    """The two sides of an #include hunk merged, or None when it isn't safe.

    Safe only when both sides just added lines: every line of the ancestor's block is still on both sides. A line one
    side removed or changed (an include renamed, or edited both ways) leaves the hunk for a person. The result is the
    incoming lines, then the current lines incoming doesn't already have (diff3 output repeats lines both sides added).
    """
    if ancestor is None or not (only_includes(current) and only_includes(incoming)):
        return None
    current_lines, incoming_lines = block_lines(current), block_lines(incoming)
    on_current = {line.strip() for line in current_lines}
    on_incoming = {line.strip() for line in incoming_lines}
    for line in block_lines(ancestor):
        if line.strip() and not (line.strip() in on_current and line.strip() in on_incoming):
            return None
    return b"".join(incoming_lines + [line for line in current_lines if line.strip() not in on_incoming])


def resolve_includes(merged):
    """Resolve the #include-only hunks of a diff3-style merge-file result. Returns (bytes, number of hunks left)."""
    left = 0

    def resolve(match):
        nonlocal left
        resolved = keep_both(match.group("ancestor"), match.group("current"), match.group("incoming"))
        if resolved is not None:
            return resolved
        left += 1
        return match.group(0)

    return HUNK.sub(resolve, merged), left


def git_merge_file(ancestor, current, incoming):
    """Three-way merge of LF bytes with `git merge-file -p --diff3`. Returns (merged bytes, conflict count).

    diff3 style puts the ancestor's lines in each conflict, which resolve_includes needs. merge-file doesn't read
    `merge.conflictStyle`, so the flag is passed."""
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
                ["git", "merge-file", "-p", "--diff3", *labels, *paths],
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
