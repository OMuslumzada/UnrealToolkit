"""Builds /Game/SelfTest/BP_BpdumpSample, the Blueprint behind tests/fixtures/bpdump.

Run in the editor of a project made by scripts/selftest.py (it needs the toolkit's editor plugins):
    ue.py py -f tests/fixtures/bpdump/make_sample.py
then `ue.py bpdump /Game/SelfTest --out <folder>` (see tests/fixtures/README.md).

It puts one of each thing bpdump condenses into a single Blueprint: variables (instance editable, replicated, an
array), a component and its bound event, a function with an input and an output, a custom event with a parameter, a
Server RPC, Sequence, ForEachLoop, Cast, nested pure calls, two exec paths that join, and a node nothing reaches.
"""
bp = "/Game/SelfTest/BP_BpdumpSample"
if unreal.EditorAssetLibrary.does_asset_exist(bp):
    unreal.EditorAssetLibrary.delete_asset(bp)
ueh.create_bp("Actor", bp)
blueprint = unreal.load_asset(bp)

# -- variables and a component
bpedit.add_variable(bp, "Health", "float", 100, category="Stats", editable=True)
bpedit.add_variable(bp, "Ammo", "int", 30, category="Stats", replicated=True)
bpedit.add_variable(bp, "Targets", "array:Actor")
subobjects = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
root = subobjects.k2_gather_subobject_data_for_blueprint(blueprint)[0]
trigger, failure = subobjects.add_new_subobject(unreal.AddNewSubobjectParams(
    parent_handle=root, new_class=unreal.BoxComponent, blueprint_context=blueprint))
assert not str(failure), failure
subobjects.rename_subobject(trigger, unreal.Text("Trigger"))

# -- ApplyDamage(Amount) -> Dead: Health -= Amount; Dead = Health <= 0
f = bpedit.add_function(bp, "ApplyDamage", inputs={"Amount": "float"}, outputs={"Dead": "bool"})
entry, result = f.node(f.entry), f.node(f.result)
minus = f.call("Subtract_DoubleDouble")
f.link(f.get("Health"), "Health", minus, "A")
f.link(entry, "Amount", minus, "B")
set_health = f.set_var("Health")
f.link(minus, "ReturnValue", set_health, "Health")
at_zero = f.call("LessEqual_DoubleDouble", B=0)
f.link(f.get("Health"), "Health", at_zero, "A")
f.link(at_zero, "ReturnValue", result, "Dead")
f.chain(entry, set_health, result)
f.tidy()
bpedit.compile(bp)

g = bpedit.graph(bp)

# -- BeginPlay: print the health, then every Character found
begin = g.event("BeginPlay")
seq = g.sequence()
say_health = g.call("PrintString")
concat = g.call("Concat_StrStr", A="Health ")
as_text = g.call("Conv_DoubleToString")
g.link(g.get("Health"), "Health", as_text, "InDouble")
g.link(as_text, "ReturnValue", concat, "B")
g.link(concat, "ReturnValue", say_health, "InString")
find = g.call("GetAllActorsOfClass", ActorClass="/Script/Engine.Character")
loop = g.macro("ForEachLoop")
g.link(find, "OutActors", loop, "Array")
cast = g.cast("Character")
g.link(loop, "Array Element", cast, "Object")
say_found = g.call("PrintString", InString="found a Character")
say_done = g.call("PrintString", InString="done looking")
g.link(begin, "then", seq, "execute")
g.link(seq, "then_0", say_health, "execute")
g.link(seq, "then_1", find, "execute")
g.link(find, "then", loop, "Exec")
g.link(loop, "LoopBody", cast, "execute")
g.link(cast, "then", say_found, "execute")
g.link(loop, "Completed", say_done, "execute")

# -- TakeHit(Amount): two branches whose False outputs join the same node
hit = g.custom_event("TakeHit", Amount="float")
positive = g.call("Greater_DoubleDouble", B=0)
g.link(hit, "Amount", positive, "A")
check = g.branch()
g.link(positive, "ReturnValue", check, "Condition")
damage = g.call("ApplyDamage")
g.link(hit, "Amount", damage, "Amount")
dead = g.branch()
g.link(damage, "Dead", dead, "Condition")
destroy = g.call("DestroyActor")
standing = g.call("PrintString", InString="still standing")
g.link(hit, "then", check, "execute")
g.link(check, "True", damage, "execute")
g.link(check, "False", standing, "execute")
g.link(damage, "then", dead, "execute")
g.link(dead, "True", destroy, "execute")
g.link(dead, "False", standing, "execute")

# -- ServerReload: a Server, Reliable RPC (FUNC_Net | FUNC_NetReliable | FUNC_NetServer)
reload = g.any_node("K2Node_CustomEvent", CustomFunctionName="ServerReload", FunctionFlags=0x40 | 0x80 | 0x00200000)
g.chain(reload, g.set_var("Ammo", Ammo=30))

bpedit.compile(bp)  # TakeHit is callable from here on

# -- a Character walking into the trigger hurts this actor
overlap = g.bound_event("Trigger", "OnComponentBeginOverlap")
cast_hit = g.cast("Character")
g.link(overlap, "OtherActor", cast_hit, "Object")
g.chain(overlap, cast_hit, g.call("TakeHit", Amount=10))

# -- reached by nothing
g.call("PrintString", InString="never runs")

g.tidy()
status = bpedit.compile(bp)
ueh.save(bp)
status
