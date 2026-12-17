-- Offline tests for route endpoint checks (route/api.lua + route/scan.lua,
-- mod 0.3.20). An endpoint the search can't use ended it at once and the
-- agent only saw "no legal path after 0 expansions" (nyx-space, three
-- route_pipe calls on Vulcanus): the start or end tile was a foreign fluid
-- connection's target, or blocked by an avoid area, fog, terrain or a tree.
local here = (arg and arg[0] or "."):match("^(.*)/[^/]+$") or "."
package.path = here .. "/../../mod/factorio-mcp/?.lua;" .. package.path

local failures = 0
local function check(cond, what)
  if cond then print("ok   " .. what) else failures = failures + 1 print("FAIL " .. what) end
end

_G.defines = { build_check_type = { blueprint_ghost = 1 }, direction = { north = 0, east = 4, south = 8, west = 12 } }
_G.prototypes = { entity = {
  pipe = { name = "pipe" },
  ["pipe-to-ground"] = { name = "pipe-to-ground", fluidbox_prototypes = { { pipe_connections = {} } } },
  ["transport-belt"] = { name = "transport-belt" },
  ["underground-belt"] = { name = "underground-belt", max_underground_distance = 5 },
} }

-- the world: lava from x >= 40, fog from x >= 60, a pump at (10.5, 5.5) whose
-- connection points east at (11.5, 5.5), a tree at (20.5, 5.5), a wall at (5.5, 9.5)
local function overlaps(e, area)
  local x, y = e.position.x, e.position.y
  return x > area[1][1] - 0.5 and x < area[2][1] + 0.5 and y > area[1][2] - 0.5 and y < area[2][2] + 0.5
end
local pump = { name = "offshore-pump", type = "offshore-pump", position = { x = 10.5, y = 5.5 }, fluids_count = 1,
  get_fluid_box_pipe_connections = function()
    return { { connection_type = "normal", position = { x = 10.5, y = 5.5 }, target_position = { x = 11.5, y = 5.5 } } }
  end }
local tree = { name = "tree-01", type = "tree", position = { x = 20.5, y = 5.5 } }
local wall = { name = "stone-wall", type = "wall", position = { x = 5.5, y = 9.5 } }
local ents = { pump, tree, wall }
local function type_ok(e, t)
  if t == nil then return true end
  if type(t) == "string" then return e.type == t end
  for _, x in ipairs(t) do if e.type == x then return true end end
  return false
end
local surface = {
  find_entities_filtered = function(f)
    local out = {}
    for _, e in ipairs(ents) do
      local near = true
      if f.area then near = overlaps(e, f.area) end
      if f.position then
        local dx, dy = e.position.x - f.position.x, e.position.y - f.position.y
        near = dx * dx + dy * dy <= (f.radius or 0.5) ^ 2
      end
      if near and type_ok(e, f.type) then out[#out + 1] = e end
    end
    return out
  end,
  count_entities_filtered = function(f)
    local n = 0
    for _, e in ipairs(ents) do if overlaps(e, f.area) and type_ok(e, f.type) then n = n + 1 end end
    return n
  end,
  can_place_entity = function(p)
    local x, y = p.position[1], p.position[2]
    if x >= 40 then return false end
    for _, e in ipairs(ents) do
      if e.type ~= "tree" and math.abs(e.position.x - x) < 0.5 and math.abs(e.position.y - y) < 0.5 then return false end
    end
    return true
  end,
  get_tile = function(x) return { name = x >= 40 and "lava" or "volcanic-soil" } end,
}
local c = { surface = surface, force = { recipes = {} }, get_item_count = function() return 0 end }
package.loaded["scripts.companion"] = { require_companion = function() return c end }
package.loaded["scripts.vision"] = {
  is_known = function(_, _, pos) return pos.x < 60 end,
  require_known = function() end,
}

local api = require("scripts.route.api")

local function err_of(params, kind)
  local ok, e = pcall(api.route, params, kind or "pipe")
  return (not ok) and tostring(e) or nil
end

local e = err_of({ from = { x = 11.5, y = 5.5 }, to = { x = 30.5, y = 5.5 }, allow_underground = false })
check(e and e:find("the start tile (11.5, 5.5) is where offshore-pump at (10.5, 5.5) connects its fluid", 1, true)
  and e:find("port=fluid", 1, true), "pipe start on a foreign fluid connection: names the owner and port=fluid")

e = err_of({ from = { x = 30.5, y = 5.5 }, to = { x = 11.5, y = 5.5 }, allow_underground = false })
check(e and e:find("the end tile (11.5, 5.5) is where offshore-pump", 1, true), "pipe end on a foreign connection")

e = err_of({ from = { x = 10.5, y = 5.5, port = "fluid" }, to = { x = 30.5, y = 7.5 }, allow_underground = false })
check(e == nil, "port=fluid on the pump: its own connection is allowed: " .. tostring(e))

e = err_of({ from = { x = 30.5, y = 2.5 }, to = { x = 12.5, y = 2.5 }, avoid = { { 29, 1, 32, 4 } }, allow_underground = false })
check(e and e:find("the start tile (30.5, 2.5) is not free: it is inside one of your avoid areas", 1, true), "avoid area named")

e = err_of({ from = { x = 30.5, y = 2.5 }, to = { x = 45.5, y = 2.5 }, allow_underground = false })
check(e and e:find("the end tile (45.5, 2.5) is not free: the ground there (lava) takes no pipe", 1, true), "terrain named")

e = err_of({ from = { x = 50.5, y = 2.5 }, to = { x = 30.5, y = 2.5 }, allow_underground = false })
check(e and e:find("the ground there (lava)", 1, true), "lava start named")

e = err_of({ from = { x = 20.5, y = 5.5 }, to = { x = 30.5, y = 2.5 }, allow_underground = false })
check(e and e:find("trees or rocks are there (clear_obstacles=true", 1, true), "tree named")

e = err_of({ from = { x = 5.5, y = 9.5 }, to = { x = 30.5, y = 9.5 }, allow_underground = false }, "belt")
check(e and e:find("the start tile (5.5, 9.5) is not free: stone-wall is there", 1, true), "belt: entity named as before")

e = err_of({ from = { x = 30.5, y = 2.5 }, to = { x = 31.5, y = 6.5 }, allow_underground = false })
check(e == nil, "a free pipe route still plans: " .. tostring(e))

print(failures == 0 and "route_endpoint_test: all ok" or ("route_endpoint_test: " .. failures .. " FAILURES"))
os.exit(failures == 0 and 0 or 1)
