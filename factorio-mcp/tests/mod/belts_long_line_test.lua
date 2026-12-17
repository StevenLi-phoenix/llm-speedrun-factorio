-- trace_belt on a long line: line dedupe must stay linear. In 2.1 every belt
-- tile is its own transport line; comparing each line with every run seen so
-- far made an 800-tile trace call line_equals ~640k times and froze a live
-- server for ~25 s (mini, 0.3.16).
local here = (arg and arg[0] or "."):match("^(.*)/[^/]+$") or "."
package.path = here .. "/../../mod/factorio-mcp/?.lua;" .. package.path

local failures = 0
local function check(cond, what)
  if cond then print("ok   " .. what) else failures = failures + 1 print("FAIL " .. what) end
end

_G.game = { tick = 0 }
local N = 1000 -- more than the 400-tile cap each way
local compares = 0
local belts, by_y = {}, {}

-- a line object; `id` says which internal line it is (shared across tiles when equal)
local function line(id, items)
  local l = { id = id }
  l.get_contents = function() return items or {} end
  l.line_equals = function(self, other) compares = compares + 1 return other ~= nil and other.id == self.id end
  l.line_length = 1
  return l
end

-- tiles 1..N moving south; tiles 10..12 share one internal line per side (a 3-tile line)
for i = 1, N do
  local y = i - 0.5
  local b = { valid = true, unit_number = i, type = "transport-belt", name = "transport-belt", direction = 8,
    position = { x = 0.5, y = y }, prototype = { belt_speed = 0.03125 } }
  local shared = i >= 10 and i <= 12
  b.get_max_transport_line_index = function() return 2 end
  b.get_transport_line = function(k)
    if shared then return line("shared-" .. k, k == 1 and { { name = "iron-plate", count = 6 } } or {}) end
    return line(i .. "-" .. k)
  end
  belts[i] = b
  by_y[y] = b
end
for i = 1, N do
  belts[i].belt_neighbours = { inputs = { belts[i - 1] }, outputs = { belts[i + 1] } }
end

local surface = {
  find_entities_filtered = function(f)
    if f.type and type(f.type) == "table" and f.type[1] == "inserter" then return {} end
    if f.position then
      local b = by_y[f.position.y]
      return b and { b } or {}
    end
    return {}
  end,
}
local char = { valid = true, surface = surface, force = { belt_stack_size_bonus = 0 }, position = { x = 0, y = 0 } }
package.loaded["scripts.companion"] = { require_companion = function() return char end, get = function() return char end }
package.loaded["scripts.vision"] = { require_known = function() end, is_known = function() return true end }
package.loaded["scripts.actions.approach"] = { pick_entity = function(cands) return cands[1] end }

local belts_mod = require("scripts.belts")
local r = belts_mod.trace({ position = { x = 0.5, y = 11.5 } })
check(r.tiles >= 400, "trace: a long line is traced up to the cap (" .. tostring(r.tiles) .. " tiles)")
check(compares <= 2 * r.tiles, string.format("trace: line dedupe is linear (%d line_equals for %d tiles)", compares, r.tiles))
local leg = r.legs[1]
check(leg and leg.left["iron-plate"] == 6, "trace: a line spanning 3 tiles counts its items once (6 plates, not 18)")

os.exit(failures == 0 and 0 or 1)
