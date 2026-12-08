# Spawning into the running game

`ueh.spawn(..., world='game')` spawns into PIE or a `ue.py net` game process (in a game process it's the default),
with properties set before the actor's construction script and BeginPlay run. It needs the UETKEditor plugin.

```python
ueh.spawn('/Game/BP_Pickup', (300, 0, 120), world='game', props={'Amount': 5, 'Kind': 'gold'}, label='Coin')
ueh.spawn('/Game/BP_Hat', (0, 0, 90), world='game', attach_to=pawn, scale=(0.5, 0.5, 0.5))  # keeps its world spot
ueh.actors(cls='BP_Pickup', world='game'); ueh.destroy('Coin', world='game')
```

```
ue.py --instance server py "ueh.spawn('/Game/BP_Pickup', (300, 0, 120), props={'Amount': 5})"   # clients see it
```

- **`props`** takes any property, Blueprint variables included, with the same loose values as the rest of the toolkit
  (lists for vectors and colours, enum names, asset paths). Expose-on-spawn variables are just the usual case.
- **On a net server,** spawn there: replicated actors and their replicated variables reach the clients.
- **Checked on UE 5.8 (2026-11-24):**
  - In PIE, a Blueprint spawned with two expose-on-spawn values, and its construction script saw them.
  - A second actor attached to the player's character and followed it.
  - On a `ue.py net` listen server, the same Blueprint spawned with `--instance server`, and the client saw a simulated
    proxy carrying the replicated values, the one set in the construction script included.
- **Checked on 5.6 and 5.7:** the same PIE test; on 5.7 also a net server's spawn, seen on the client with its
  replicated values.
- **What tripped up the first version:** Python can't spawn deferred (`BeginDeferredActorSpawnFromClass` and
  `FinishSpawningActor` aren't exposed), and setting properties after a normal spawn is too late for the construction
  script and BeginPlay. The plugin's `UETKGameLibrary.begin_spawn` / `finish_spawn` split the spawn around them.

## Landscapes

Python can't make a landscape (the Landscape mode's "Create" and "Import" are editor UI). UETKEditor's
`unreal.UETKLandscapeLibrary.create_landscape_from_r16(path, components_x, components_y, quads_per_section,
sections_per_component, location, scale, material, label)` does what "Import from File" does, from a script:

- **The file:** raw 16-bit little-endian heights, row by row (X fastest), `(components_x * quads_per_component + 1)` by
  `(components_y * quads_per_component + 1)` samples, `quads_per_component = sections_per_component * quads_per_section`.
  Write it with numpy: `np.round(32768 + metres * 128 * 100 / scale_z).astype('<u2').tofile(path)`. With `scale.z` 100
  a unit is 1/128 m (0.78 cm), 32768 is Z 0, and the range is about ±256 m.
- `quads_per_section`: 7, 15, 31, 63, 127 or 255; `sections_per_component`: 1 or 2 (as in the Landscape mode).
- `location`: the first sample (the landscape's min X, min Y corner); `scale`: cm per quad in X and Y.
- It returns the `Landscape` actor, or `None` with the reason in the log (`UETK landscape:`), e.g. a file of the wrong size.
- One landscape actor, no streaming proxies: not for a grid-based (World Partition) world bigger than one region.
- Any material works for a blockout; paint layers aren't set up.

A blockout recipe: compute the ground in numpy, lower it under the roads (their slabs' tops at the road's height, the
ground 20 cm under them) and blend it back over 15 m, then place the roads and buildings on the same heights.
Sizes: 13 x 10 components of 63 quads at 2 m is 1.6 x 1.3 km, about 0.5 M samples, a second to import.

**Reading and changing a landscape's heights** (after hand sculpting, say), same library:
- `get_landscape_edit_layers(landscape)`: the edit layers' names, in order. A landscape made this way has one, `Layer`.
- `get_landscape_heights(landscape, x1, y1, x2, y2, layer_index)`: raw values (as in the file above) of samples
  `x1..x2`, `y1..y2` inclusive, row by row. Sample `(i, j)` is at `location + (i, j) * scale.xy` in world space. A layer
  other than the first holds offsets around 32768.
- `set_landscape_heights(landscape, x1, y1, x2, y2, values, layer_index)`: writes them into that edit layer as a
  sculpting tool does (one undo step) and updates the landscape. Half a million values through Python take seconds.
- `export_landscape_heightmap(landscape, path)`: the final heights (all layers) to `.r16` or `.png`, as the Landscape
  mode's Export: a backup before scripted changes. It marks the level unsaved: save again after it.
- A recipe for fitting ground to moved roads: trace down at each sample in a road's footprint ignoring the landscape for
  the road's top, lower the ground to 20 cm under it, blend outward with a cosine over ~15 m (the largest need wins),
  write the region back. Keep the values you read: `min(now, before)` undoes any raising later.
- `LandscapeEdit.h` includes `InstancedFoliageActor.h`: a module using it needs `Foliage` as well as `Landscape`.
