# Source control

## Diversion: a text merge tool

[Diversion](https://www.diversion.dev/) (`dv`) merges text files itself, and when it can't, `dv update` stops with an
open merge and points to its web app. It can hand the conflicting files to an external merge tool instead.
`scripts/dv_merge_tool.py` is one for code and config files:

```
dv merge-tool add --name uetk-text --pattern "\.(h|hpp|cpp|cs|ini|py|md|txt|json)$" --cmd 'python <toolkit>/scripts/dv_merge_tool.py $ANCESTOR $CURRENT $INCOMING $RESULT'
dv update --conflict_resolution merge-tool      # or: dv merge <branch> --conflict_resolution merge-tool
dv merge-tool -l                                # the configured tools
dv merge-tool -d uetk-text                      # remove it
```

Put the toolkit's folder in place of `<toolkit>`. The single quotes keep PowerShell and bash from expanding
`$ANCESTOR` and the others, which dv fills in. The pattern is a regular expression on the file path; leave
binary assets (`.uasset`, `.umap`) out, they can't be merged as text.

What it does with each file:

- **Line endings are normalised first.** All three versions go through `git merge-file` with LF endings, and the
  result gets the current file's endings back. A file one person saved with CRLF and another with LF no longer
  conflicts as a whole.
- **A clean merge** is written and the tool exits 0; dv marks the file merged.
- **A conflict in which both sides only added `#include` lines** (two people adding includes at the same place, the
  commonest conflict in Unreal C++) is resolved by keeping both blocks, incoming first, each line once. It is resolved
  only when every include the ancestor had there is still on both sides: an include one side removed or changed (a
  renamed header, or the same line edited two ways) leaves the conflict for a person, so a deleted include is never
  brought back.
- **Any other conflict** is written with its conflict markers and the tool exits 1, so dv leaves the file open: fix the
  markers by hand (or in the web app) and finish the merge. The markers are diff3 style: between `|||||||` and
  `=======` is what the ancestor had.
- Exit 2 when it can't merge at all (a missing file, no `git` on PATH); then it writes nothing. A UTF-16 file (Unreal
  writes some `.ini` files that way) is binary to git, so it ends here too and is left to dv.

It needs Python 3 and git on PATH, nothing else.

### Seeing a merge before it happens

To know what a `dv update` will run into, rebuild the incoming side in a scratch copy first: `dv diff --base A
--compare B` (A = the commit your workspace is on, B = the branch head) lists what changed between them; apply it to a
copy of the touched files and run the tool on (base, yours, theirs). Keep the copy under a short path such as `C:\m`:
Unreal source paths are long, and a scratch folder deep in the user profile went past Windows' 260-character limit.

## Checked on

Diversion CLI on Windows 11 with a UE 5.6 C++ project, 2026-11: `dv update` merges of teammates' commits over local
changes (C++ sources and headers, `.ini` files, Markdown), resolved with this tool apart from a few hunks merged by
hand. The tests (`tests/test_dv_merge_tool.py`) run `git merge-file` on Windows and Linux.

## What tripped up the first version

- **A plain `dv update` over local changes** to the same files as an incoming commit left an open merge and pointed
  to the web app; the CLI has no interactive merge. Registering a merge tool and re-running `dv update
  --conflict_resolution merge-tool` is the way to finish it from the command line.
- **CRLF against LF:** a file saved with CRLF on one side and LF on the other conflicted from the first line to the
  last, though only a few lines really differed. Normalise before merging, restore after.
- **Keeping both sides of an `#include` conflict without the ancestor** brought back an include one side had replaced
  (the ancestor's `B.h`, changed to `C.h` on one side while the other added `D.h` after it, came out as `B.h`, `D.h`,
  `C.h`). The tool now asks `git merge-file` for `--diff3`; `-c merge.conflictStyle=diff3` had no effect on
  `merge-file` (git 2.53). diff3 output also repeats lines both sides added, hence "each line once".
- **A scratch copy deep in the user profile** (for the preview above) broke Windows' 260-character path limit on
  Unreal's long source paths. A short root such as `C:\m` works.
