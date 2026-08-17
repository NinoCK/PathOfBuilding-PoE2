-- M0 feasibility spike: does the PoB2 Lua engine run unmodified under a bare LuaJIT,
-- with no SimpleGraphic host at all, and how fast is the calculation engine?
--
-- This is the Android port's core premise. If the engine needs host services to
-- compute, the "keep the Lua, replace the host" strategy does not hold.
--
-- Run via android/tools/run_spike.sh (which builds LuaJIT + lua-utf8 and sets paths).
-- Must be executed with the working directory set to src/.

local function clock() return os.clock() end
local phase = {}
local function mark(name, t0)
	local dt = clock() - t0
	phase[#phase + 1] = { name = name, ms = dt * 1000 }
	return dt
end

local function mib() return collectgarbage("count") / 1024 end

io.write("=== PoB2 Android M0 spike ===\n")
io.write(string.format("interpreter : %s\n", _VERSION))
if jit then
	io.write(string.format("luajit      : %s (%s/%s)\n", jit.version, jit.os, jit.arch))
	io.write(string.format("jit enabled : %s\n", tostring(jit.status())))
else
	io.write("luajit      : NOT LuaJIT — running on plain Lua\n")
end

-- Phase 1: boot the whole application headless (loads Launch, Main, all data, the tree)
local t0 = clock()
dofile("HeadlessWrapper.lua")
local bootS = mark("boot (engine + data + tree 0_5)", t0)
local bootMem = mib()

assert(build, "HeadlessWrapper did not expose `build` — engine failed to reach BUILD mode")

-- Phase 2: create a fresh build and take a baseline calculation
t0 = clock()
newBuild()
mark("newBuild()", t0)

local out = build.calcsTab.mainOutput
assert(out, "no mainOutput after newBuild() — the calc engine did not run")
io.write(string.format("\nbaseline unarmed CritChance = %s\n", tostring(out.CritChance)))

-- Phase 3: a representative edit cycle — equip a weapon, socket a skill, recalculate.
-- This is the operation a user triggers constantly, so it is the latency that matters.
t0 = clock()
build.itemsTab:CreateDisplayItemFromRaw([[
New Item
Razor Quarterstaff
]])
build.itemsTab:AddDisplayItem()
build.skillsTab:PasteSocketGroup("Fireball 20/0  1")
build.mainSocketGroup = 1
runCallback("OnFrame")
mark("equip item + socket skill + recalc", t0)

out = build.calcsTab.mainOutput
io.write(string.format("after Fireball  CritMultiplier = %s\n", tostring(out.CritMultiplier)))
io.write(string.format("                Life           = %s\n", tostring(out.Life)))
io.write(string.format("                Mana           = %s\n", tostring(out.Mana)))

-- Phase 4: steady-state recalculation cost. This is the number that decides whether
-- the UI can stay interactive on a phone, since OnFrame drives recalculation.
local ITER = 20
t0 = clock()
for _ = 1, ITER do
	build.buildFlag = true
	runCallback("OnFrame")
end
local loopS = mark(string.format("%d x full recalc frame", ITER), t0)

-- Phase 5: allocate a chunk of passive tree, which is the heaviest common edit
local spec = build.spec
local allocated = 0
if spec and spec.nodes then
	t0 = clock()
	local n = 0
	for nodeId, node in pairs(spec.nodes) do
		if node and not node.alloc and node.type == "Normal" and n < 30 then
			spec:AllocNode(node, nil)
			n = n + 1
		end
	end
	spec:BuildAllDependsAndPaths()
	build.buildFlag = true
	runCallback("OnFrame")
	allocated = n
	mark(string.format("allocate %d passive nodes + recalc", n), t0)
end

io.write("\n--- timings (CPU) ---\n")
for _, p in ipairs(phase) do
	io.write(string.format("%-40s %9.1f ms\n", p.name, p.ms))
end

io.write("\n--- steady state ---\n")
io.write(string.format("%-40s %9.1f ms\n", "per recalc frame", loopS * 1000 / ITER))
io.write(string.format("%-40s %9.1f\n", "implied recalc fps", ITER / loopS))

io.write("\n--- memory ---\n")
io.write(string.format("%-40s %9.1f MiB\n", "Lua heap after boot", bootMem))
io.write(string.format("%-40s %9.1f MiB\n", "Lua heap now", mib()))
collectgarbage("collect")
io.write(string.format("%-40s %9.1f MiB\n", "Lua heap after full GC", mib()))

io.write("\n--- verdict ---\n")
io.write(string.format("engine ran headless with zero host services : %s\n", "YES"))
io.write(string.format("nodes allocated in spike                    : %d\n", allocated))
io.write(string.format("boot wall cost                              : %.1f s\n", bootS))
