-- Offline tests for actions/ride_rocket.lua (0.3.19): a rocket carrying a
-- character takes only the character — on 2.1.25 the silo kept 500
-- metallurgic packs while the launch record listed them as sent. The record
-- must carry no cargo, and the result names what stayed in the silo.
local here = (arg and arg[0] or "."):match("^(.*)/[^/]+$") or "."
package.path = here .. "/../../mod/factorio-mcp/?.lua;" .. package.path

local failures = 0
local function check(cond, what)
  if cond then print("ok   " .. what) else failures = failures + 1 print("FAIL " .. what) end
end

local ST = { building_rocket = 0, rocket_ready = 7, launch_starting = 8 }
_G.defines = {
  rocket_silo_status = ST,
  entity_status = { working = 1 },
  inventory = { rocket_silo_rocket = 9, cargo_unit = 1 },
  cargo_destination = { station = 2 },
}
_G.game = { tick = 1000, print = function() end, get_player = function() return nil end }
_G.storage = {}
_G.helpers = { write_file = function() end, table_to_json = function() return "{}" end }
_G.script = { active_mods = { ["factorio-mcp"] = "test", ["space-age"] = "test" } }
require("scripts.state").init()

local planet_surface = { name = "vulcanus", planet = { name = "vulcanus" } }
local platform_surface = { name = "platform-1" }
local platform = { name = "Nyx-Vulcanus", space_location = { name = "vulcanus" }, hub = { valid = true },
  surface = platform_surface }
local c = { surface = planet_surface, reach_distance = 10, force = {} }

package.loaded["scripts.companion"] = {
  context = function() return "nyx-space" end,
  get = function() return c end,
  require_companion = function() return c end,
}
package.loaded["scripts.actions.approach"] = { ensure = function() return "ok" end }
package.loaded["scripts.space"] = {
  find_platform = function() return platform end,
  platform_of_surface = function(s) return s == platform_surface and platform or nil end,
}

local function inventory(contents)
  return { get_contents = function()
    local out = {}
    for name, count in pairs(contents) do out[#out + 1] = { name = name, count = count } end
    return out
  end }
end

-- a ready silo whose launch, like 2.1 with a passenger, leaves the cargo in the silo
local function silo(cargo)
  local s = { valid = true, unit_number = 7, position = { x = 54.5, y = -20.5 }, surface = planet_surface,
    prototype = { rocket_parts_required = 50 }, rocket_parts = 0, rocket_silo_status = ST.rocket_ready,
    rocket = { valid = true }, status = 1, launched = {} }
  function s.get_inventory() return inventory(cargo) end
  function s.launch_rocket(dest, character)
    s.launched[#s.launched + 1] = { dest = dest, character = character }
    s.rocket, s.rocket_silo_status = nil, ST.building_rocket
    return true
  end
  return s
end

local ride = require("scripts.actions.ride_rocket")

local function run(cargo)
  local s = silo(cargo)
  planet_surface.find_entities_filtered = function() return { s } end
  c.surface, c.cargo_pod = planet_surface, nil
  storage.rocket = nil
  local task = { target = { x = 54.5, y = -20.5 }, platform = "Nyx-Vulcanus" }
  ride.start(task)
  local r = ride.tick(task)
  check(r == nil and #s.launched == 1 and s.launched[1].character == c and s.launched[1].dest.station == platform.hub,
    "launches the rocket to the hub with the character")
  local pending = storage.rocket.pending[7]
  check(pending and next(pending.cargo) == nil, "the launch record lists no cargo")
  c.surface = platform_surface
  game.tick = game.tick + 600
  return ride.tick(task)
end

do -- cargo left in the silo is named in the result
  local r = run({ ["metallurgic-science-pack"] = 500, ["firearm-magazine"] = 50 })
  check(r and r.status == "done" and r.detail:find("arrived on platform 'Nyx-Vulcanus'", 1, true), "arrives")
  check(r.detail:find("did not come along", 1, true)
    and r.detail:find("50 firearm-magazine, 500 metallurgic-science-pack stays in the silo at (54.5, -20.5)", 1, true)
    and r.detail:find("launch_rocket", 1, true), "names the cargo that stayed and where")
end

do -- an empty silo: no note
  local r = run({})
  check(r and r.status == "done" and not r.detail:find("did not come along", 1, true), "no note when nothing stayed")
end

print(failures == 0 and "ride_rocket_test: all ok" or ("ride_rocket_test: " .. failures .. " FAILURES"))
os.exit(failures == 0 and 0 or 1)
