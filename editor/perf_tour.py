"""The in-game half of `ue.py perf tour`: runs inside a standalone game process (-game), not in the editor.

`ue.py perf tour <label>` starts the game with `-ExecCmds="py <this file>" -UETKTour=<label>`; this script reads its
spec from <Project>/Saved/UnrealToolkit/perf/<label>.tour/spec.json (written by uetk/tour.py), then, from a Slate
post-tick callback:

1. waits for a player controller, then `warmup` seconds (streaming, shader compiles, start-up work);
2. runs SETUP (no v-sync or frame cap, GPU stats in the CSV, no GPU Visualizer window), then the spec's `exec`
   commands;
3. per view: moves the pawn there (or leaves it where it started), waits `settle` seconds, records the CSV profiler
   for `seconds` (the Slate tick's frame times too, a fallback), then `gpu_frames` times, `gpu_gap` seconds apart,
   writes a `UETK>> ProfileGPU view=<name> capture=<n>` marker to the log and runs ProfileGPU; takes a screenshot
   (HighResShot) a second after the last one and waits `profile_wait` seconds;
4. writes results.json next to the spec and quits.

It only measures and writes files: uetk/tour.py reads the CSVs and the ProfileGPU tables out of the log afterwards.
It depends on nothing but `unreal` (no bridge, no ueh), so it runs in any -game process with the Python plugin on.
"""
import glob
import json
import os
import re
import traceback

import unreal

MARKER = "UETK>>"
# Before the first view: no v-sync or frame cap, GPU stats in the CSV, and no GPU Visualizer window (outside the
# editor ProfileGPU opens one, and it keeps drawing: the next view measured 3 ms slower on a template project).
SETUP = ["r.VSync 0", "t.MaxFPS 0", "r.GPUCsvStatsEnabled 1", "r.ProfileGPU.ShowUI 0"]
_cmdline = unreal.SystemLibrary.get_command_line()
_match = re.search(r"-UETKTour=([A-Za-z0-9_.-]+)", _cmdline)
LABEL = _match.group(1) if _match else None
SAVED = unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())
TOUR_DIR = os.path.join(SAVED, "UnrealToolkit", "perf", "%s.tour" % LABEL)
CSV_DIR = os.path.join(SAVED, "Profiling", "CSV")


def log(message):
    unreal.log("%s %s" % (MARKER, message))


def world_and_pc():
    """The game world and its first local player controller (None, None while the map loads).

    Slow: ObjectIterator walks the engine's objects. Called every frame, it added about 4 ms of game thread
    (`Slate::Tick` in a trace, UE 5.8), so the tour finds them once and keeps them."""
    for pc in unreal.ObjectIterator(unreal.PlayerController):
        world = pc.get_world()
        if world and pc.is_local_controller():
            return world, pc
    return None, None


def console(world, pc, command):
    unreal.SystemLibrary.execute_console_command(world, command, pc)


def half_height(pawn):
    """How far the pawn's origin sits above its feet: the capsule's half height, else 100 cm."""
    for capsule in pawn.get_components_by_class(unreal.CapsuleComponent):
        return capsule.get_scaled_capsule_half_height()
    return 100.0


def ground_z(world, pawn, x, y):
    """The first blocking surface straight down at (x, y), on the visibility channel; None if there is none."""
    hit = unreal.SystemLibrary.line_trace_single(world, unreal.Vector(x, y, 100000.0), unreal.Vector(x, y, -100000.0),
                                                 unreal.TraceTypeQuery.TRACE_TYPE_QUERY1, False, [pawn],
                                                 unreal.DrawDebugTrace.NONE, True)
    return hit.to_tuple()[4].z if hit else None


def place(world, pc, view):
    """Moves the pawn to the view's location (z None = standing on the ground there) and turns the view.
    Returns the location used, or None when the view keeps the start."""
    pawn = pc.get_controlled_pawn()
    location = view.get("location")
    used = None
    if location is not None and pawn:
        x, y, z = location
        if z is None:
            floor = ground_z(world, pawn, x, y)
            if floor is None:
                raise RuntimeError("view %r: nothing to stand on below (%s, %s)" % (view["name"], x, y))
            z = floor + half_height(pawn) + 2.0
        pawn.set_actor_location(unreal.Vector(x, y, z), False, True)
        used = [x, y, z]
    rotation = view.get("rotation")
    if rotation is not None:
        pc.set_control_rotation(unreal.Rotator(roll=0.0, pitch=rotation[0], yaw=rotation[1]))
    return used


def csv_files():
    return set(glob.glob(os.path.join(CSV_DIR, "*.csv")))


class Tour:
    def __init__(self, spec):
        self.spec = spec
        self.views = spec["views"]
        self.phase = "load"
        self.phase_t = 0.0
        self.index = 0
        self.frames = []
        self.csv_before = set()
        self.shot_taken = False
        self.captures = 0
        self.results = {"label": LABEL, "views": {}, "errors": []}
        self.handle = None
        self.world = self.pc = None
        self.look_t = 0.0

    def next_phase(self, phase):
        self.phase, self.phase_t = phase, 0.0

    def finish(self, world, pc):
        # Unregistered first, so a failure below can't run again every frame.
        unreal.unregister_slate_post_tick_callback(self.handle)
        try:
            path = os.path.join(TOUR_DIR, "results.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.results, f, indent=1)
            log("done " + path)
        finally:
            if world:
                console(world, pc, "quit")
            else:
                unreal.SystemLibrary.quit_editor()

    def tick(self, dt):
        try:
            self._tick(dt)
        except Exception:
            self.results["errors"].append(traceback.format_exc())
            unreal.log_error("%s tour failed:\n%s" % (MARKER, traceback.format_exc()))
            self.finish(self.world, self.pc)

    def _tick(self, dt):
        self.phase_t += dt
        spec = self.spec
        if self.phase == "measure":
            # Every frame of the measurement: as little Python as possible, since it runs on the game thread.
            self.frames.append(dt * 1000.0)
            if self.phase_t < spec["seconds"]:
                return
        if self.phase == "load":
            self.look_t += dt
            if self.look_t < 0.5:
                return
            self.look_t = 0.0
            self.world, self.pc = world_and_pc()
            if self.world:
                log("world %s, warming up %.0f s" % (self.world.get_name(), spec["warmup"]))
                self.next_phase("warmup")
            elif self.phase_t > spec["load_timeout"]:
                raise RuntimeError("no local player controller after %.0f s" % spec["load_timeout"])
            return
        world, pc = self.world, self.pc
        if self.phase != "measure" and not unreal.SystemLibrary.is_valid(pc):
            raise RuntimeError("the player controller went away during the tour (a map change?)")
        view = self.views[self.index]
        if self.phase == "warmup":
            if self.phase_t < spec["warmup"]:
                return
            for command in SETUP + list(spec["exec"]):
                console(world, pc, command)
            self.results["exec"] = list(spec["exec"])
            self.results["pawn"] = pc.get_controlled_pawn().get_class().get_name() if pc.get_controlled_pawn() else None
            self.results["views"][view["name"]] = {"location": place(world, pc, view)}
            self.next_phase("settle")
        elif self.phase == "settle":
            if self.phase_t < spec["settle"]:
                return
            self.frames = []
            self.csv_before = csv_files()
            console(world, pc, "CsvProfile Start")
            self.next_phase("measure")
        elif self.phase == "measure":
            console(world, pc, "CsvProfile Stop")
            result = self.results["views"][view["name"]]
            result["frame_ms"] = [round(ms, 3) for ms in self.frames]
            self.captures = 0
            self.shot_taken = False
            self.next_phase("profile")
        elif self.phase == "profile":
            # Several ProfileGPU frames, a gap apart so each dump reaches the log before the next marker: a single
            # frame's passes vary by about a millisecond, uetk/tour.py takes each pass's median.
            frames, gap = int(spec.get("gpu_frames", 1)), spec.get("gpu_gap", 1.0)
            if self.captures < frames and self.phase_t >= self.captures * gap:
                self.captures += 1
                log("ProfileGPU view=%s capture=%d" % (view["name"], self.captures))
                console(world, pc, "ProfileGPU")
            last = (frames - 1) * gap
            if spec["shots"] and not self.shot_taken and self.phase_t >= last + 1.0:
                shot = os.path.join(TOUR_DIR, "shots", "%s.png" % view["name"]).replace("\\", "/")
                console(world, pc, "HighResShot 1 filename=%s" % shot)
                self.results["views"][view["name"]]["shot"] = shot
                self.shot_taken = True
            if self.captures < frames or self.phase_t < last + spec["profile_wait"]:
                return
            new = sorted(csv_files() - self.csv_before, key=os.path.getmtime)
            self.results["views"][view["name"]]["csv"] = new[-1] if new else None
            self.index += 1
            if self.index >= len(self.views):
                self.finish(world, pc)
                return
            view = self.views[self.index]
            self.results["views"][view["name"]] = {"location": place(world, pc, view)}
            self.next_phase("settle")


def main():
    if not LABEL:
        unreal.log_error("%s perf_tour.py needs -UETKTour=<label> on the command line" % MARKER)
        return
    with open(os.path.join(TOUR_DIR, "spec.json"), encoding="utf-8") as f:
        spec = json.load(f)
    tour = Tour(spec)
    tour.handle = unreal.register_slate_post_tick_callback(tour.tick)
    log("tour %s armed: %d views" % (LABEL, len(spec["views"])))


main()
