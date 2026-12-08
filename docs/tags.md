# Gameplay tags

`ue.py tags` lists a project's gameplay tags with where each one comes from, adds, renames and removes them, and finds
the assets that use one.

```
ue.py tags list                          # every tag from the ini files and the project's C++, as a tree
ue.py tags list Weapon --live            # the running editor's tags, from every source (tag tables, plugins, engine)
ue.py tags add Weapon.Rifle --comment "long gun"
ue.py tags add Ability.Fire --source Abilities        # into Config/Tags/Abilities.ini instead
ue.py tags rename Weapon.Rifle Weapon.Carbine          # children too, each with a redirect
ue.py tags usage Weapon.Carbine          # the packages that reference it (asset registry)
ue.py tags remove Weapon.Carbine         # refused while assets still use it
```

```
Ability                          Ability                                  (implicit: a parent)
  Fire                           Ability.Fire                             Config/Tags/Abilities.ini:2
Arms                             Arms                                     (implicit: a parent)
  Rifle                          Arms.Rifle                               (implicit: a parent)
    Ammo                         Arms.Rifle.Ammo                          Config/DefaultGameplayTags.ini:3  # Rounds left
2 tag(s), 3 implicit parent(s), 1 redirect(s)
```

## Where tags come from

UE 5.8 builds the tag tree from (`GameplayTagsManager.cpp`, `ConstructGameplayTagTree`):

- `Config/DefaultGameplayTags.ini`: `+GameplayTagList=(Tag="A.B",DevComment="...")` lines in
  `[/Script/GameplayTags.GameplayTagsSettings]`, with the settings (`ImportTagsFromConfig`, `InvalidTagCharacters`,
  redirects, tag tables).
- `Config/Tags/**/*.ini`: the same lines under `[/Script/GameplayTags.GameplayTagsList]`, one file per tag source.
  Plugins' `Config/Tags` files are read the same way.
- C++: `UE_DEFINE_GAMEPLAY_TAG(Name, "A.B")` and its `_COMMENT` and `_STATIC` forms.
- Tag tables: DataTable assets listed in `GameplayTagTableList`.

A tag's parents exist implicitly: `A.B` makes `A`. `tags list` reads the ini files and the project's C++ (`Source/`
and `Plugins/*/Source/`) without an editor; tag tables and engine or marketplace plugins' tags need `--live`. It warns
when `ImportTagsFromConfig` is off, since the engine then ignores every ini tag.

## Changing tags

With the editor running, `add`, `rename` and `remove` go through the editor's own tag functions (the ones Project
Settings uses, reached through the UETKEditor plugin's `UETKTagsLibrary`), so its tag tree is current at once and no
restart is needed. They report problems as editor toasts and in the log, never in a dialog. Without an editor the
toolkit edits the ini files itself, in the format the editor writes (lines sorted, the file's encoding kept); the next
editor start reads them.

- **Names** are checked as the engine checks them: not empty, no leading or trailing period or space, none of
  `InvalidTagCharacters` (`"`, `'`, `,` by default) or line breaks, and no empty part (`A..B`). A tag that already
  exists, in any spelling (tags compare case-insensitively), is refused.
- **`rename`** renames the tag and its children and leaves a redirect for each,
  `+GameplayTagRedirects=(OldTagName="A",NewTagName="B")`, so assets saved with the old name load the new one. Tags
  defined in C++ or a plugin's files are refused: change them there.
- **`remove`** first asks the asset registry which packages reference the tag (in the running editor, else in a
  headless one, about 10 s on a template project) and refuses while any do: change them, or rename the tag instead.
  `--no-check` skips that; the running editor still refuses on its own. Removing a tag also removes the redirects
  that pointed to it. A removed tag with children still exists implicitly.
- **`usage`** lists the packages whose saved data references the tag (tag properties are registered with the asset
  registry as searchable names); a tag used only in C++ or in config isn't found this way.

## Checked on

UE 5.8.3 against a First Person template project (2026-12-09), which has no tags of its own: adding, listing,
renaming (children included) and removing in the ini files with no editor, and the same through the running editor; a
Blueprint whose variable holds a tag, found by `usage` in the editor and headless, and `remove` refused for it both
ways. `list --live` showed the 17 tags the editor knows, engine plugins' included. The editor functions used exist
with the same signatures in 5.6 and 5.7, but haven't been run there.

## What tripped up the first version

- **`remove` left a dangling redirect:** after a rename, removing the new tag left
  `+GameplayTagRedirects=(OldTagName="Old",NewTagName="New")`, pointing assets at a tag that no longer exists. Redirects
  to a removed tag go with it now.
- **The editor's refusal says little:** removing a referenced tag through the editor returns only false (its reason is
  a toast). `remove` checks the references first, so the error names the assets.
- **Implicit parents in the editor's list carry a child's comment** (`GetTagEditorData`); `list --live` shows comments
  only for explicit tags.
