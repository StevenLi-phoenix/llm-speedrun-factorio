-- start_research: queue a technology on the companion's force.
-- list_technologies: the whole tech tree — internal name (exactly what
--   start_research takes), status, prerequisites, research bill — plus the
--   live research queue in order. Before this the fleet discovered techs
--   only by name-probe or by start_research's error text, so the
--   unlocked-but-unresearched set was invisible and leverage techs sat
--   undeveloped while the queue ran the critical path.
-- cancel_research: remove a technology from the queue. A tech queued more
--   than once (levels of an infinite tech) loses its LAST copy, so the level
--   in progress keeps running; all=true removes every copy. Removing the
--   research in progress is allowed: the engine keeps its progress in
--   saved_progress and resumes from there when it is queued again (verified
--   live on 2.1.25 — 15.4% before, 15.4% after switching away and back).
-- start_research{first=true}: put the tech at the front so it starts now; the
--   previous head's progress is kept the same way.
local companion = require("scripts.companion")

local M = {}

local function force_of_caller()
  local c = companion.get()
  return (c and c.force) or game.forces.player
end

-- Display label derived from the internal name: the Lua API has no
-- synchronous locale resolve server-side, so this is the kebab name
-- prettified ("fast-inserter" -> "Fast inserter"). The internal name is
-- authoritative and exactly what start_research takes.
local function label_of(name)
  local s = (name:gsub("%-", " "))
  return (s:gsub("^%l", string.upper))
end

local function queue_of(force)
  local q = {}
  pcall(function()
    for _, t in ipairs(force.research_queue or {}) do q[#q + 1] = t end
  end)
  return q
end

local function names_of(q)
  local out = {}
  for _, t in ipairs(q) do out[#out + 1] = t.name end
  return out
end

local function current_of(force)
  local ok, cr = pcall(function() return force.current_research end)
  return ok and cr or nil
end

local function progress_of(force)
  local ok, p = pcall(function() return force.research_progress or 0 end)
  return ok and p or 0
end

-- Write a new queue and report what the engine actually kept. `head_before`
-- staying the head must keep its progress: a rewrite that resets it gets the
-- old value put back (no tick passes inside one RPC).
local function write_queue(force, new_queue)
  local head_before = current_of(force)
  local head_name = head_before and head_before.name
  local progress_before = progress_of(force)
  local wrote, werr = pcall(function() force.research_queue = new_queue end)
  if not wrote then
    error("the engine refused the queue rewrite: " .. tostring(werr))
  end
  local after = names_of(queue_of(force))
  local want, have = {}, {}
  for _, t in ipairs(new_queue) do want[t.name] = (want[t.name] or 0) + 1 end
  for _, n in ipairs(after) do have[n] = (have[n] or 0) + 1 end
  local dropped = {}
  for _, t in ipairs(new_queue) do
    if (have[t.name] or 0) < want[t.name] then
      dropped[#dropped + 1] = t.name
      have[t.name] = (have[t.name] or 0) + 1
    end
  end
  local restored = false
  local head_now = current_of(force)
  if head_name and head_now and head_now.name == head_name and progress_of(force) < progress_before then
    restored = pcall(function() force.research_progress = progress_before end)
  end
  return after, dropped, restored, head_name, progress_before
end

local function missing_prereqs(tech)
  local missing = {}
  for prereq_name, prereq in pairs(tech.prerequisites) do
    if not prereq.researched then
      local is_trigger = prereq.prototype.research_trigger ~= nil
      missing[#missing + 1] = prereq_name
        .. (is_trigger and " (unlocks via an in-game action, not lab research)" or "")
    end
  end
  return missing
end

local function put_first(force, tech)
  local name = tech.name
  local q = queue_of(force)
  local cur = current_of(force)
  if cur and cur.name == name and q[1] and q[1].name == name then
    return { queued = true, technology = name, first = true, queue = names_of(q), note = "already in progress" }
  end
  if tech.researched then error("already researched: " .. name) end
  local missing = missing_prereqs(tech)
  if #missing > 0 then
    error("can't start " .. name .. " yet — missing prerequisites: " .. table.concat(missing, ", "))
  end
  local new_queue, moved = { tech }, false
  for _, t in ipairs(q) do
    if t.name == name and not moved then moved = true else new_queue[#new_queue + 1] = t end
  end
  local after, dropped, _, head_name, progress_before = write_queue(force, new_queue)
  if after[1] ~= name then
    error("the engine did not put " .. name .. " first; queue now: " .. table.concat(after, ", "))
  end
  local out = { queued = true, technology = name, first = true, queue = after }
  if #dropped > 0 then out.dropped = dropped end
  if head_name and head_name ~= name then
    out.paused = head_name
    out.paused_progress = math.floor(progress_before * 100 + 0.5)
  end
  return out
end

function M.start_research(params)
  local name = params.technology
  if type(name) ~= "string" or name == "" then
    error('start_research needs a technology name, e.g. {"technology": "logistics"}')
  end

  local force = force_of_caller()

  local ok, tech = pcall(function() return force.technologies[name] end)
  if not ok or not tech then
    error("unknown technology: " .. name)
  end
  if params.first then
    return put_first(force, tech)
  end
  if tech.researched then
    error("already researched: " .. name)
  end
  for _, queued in ipairs(force.research_queue or {}) do
    if queued.name == name then
      error(name .. " is already in the research queue")
    end
  end
  if not force.add_research(name) then
    -- Most common cause: an unresearched trigger-tech prerequisite (2.0 early
    -- techs unlock by doing things in the world, not in a lab).
    local missing = missing_prereqs(tech)
    if #missing > 0 then
      error("can't queue " .. name .. " yet — missing prerequisites: " .. table.concat(missing, ", "))
    end
    local n = #queue_of(force)
    error("could not queue " .. name .. " — the game refused it"
      .. (n > 0 and (" (the queue holds " .. n .. " entries and may be full: cancel_research one,"
        .. " or start_research with first=true to put it in front)") or ""))
  end

  return { queued = true, technology = name }
end

local STATUS_LIST = { "researched", "in-progress", "queued", "available", "trigger", "locked", "all" }
local STATUS = {}
for _, s in ipairs(STATUS_LIST) do STATUS[s] = true end

-- Safe reads: LuaObjects raise on unknown members, and 2.0.77 must survive
-- every field this touches (each is pcall-guarded; on refusal the default
-- degrades the output honestly instead of failing the whole read).
local function safe(fn, default)
  local ok, v = pcall(fn)
  if ok then return v end
  return default
end

function M.list_technologies(params)
  params = params or {}
  local want = params.status or "available"
  if not STATUS[want] then
    error("status must be one of: " .. table.concat(STATUS_LIST, ", "))
  end
  local search = type(params.search) == "string" and params.search or ""
  search = search:lower()
  if search == "" then search = nil end

  local force = force_of_caller()

  -- live queue, in order ([1] is the research in progress)
  local queue, qpos = {}, {}
  safe(function()
    for i, t in ipairs(force.research_queue or {}) do
      qpos[t.name] = i
      queue[#queue + 1] = t.name
    end
  end)
  local current_name = safe(function()
    local cr = force.current_research
    return cr and cr.name or nil
  end, nil)
  local progress = safe(function() return force.research_progress or 0 end, 0)

  local counts = { researched = 0, ["in-progress"] = 0, queued = 0, available = 0, trigger = 0, locked = 0 }
  local techs = {}
  for name, tech in pairs(force.technologies) do
    local status
    if tech.researched then status = "researched"
    elseif name == current_name then status = "in-progress"
    elseif qpos[name] then status = "queued"
    else
      -- trigger techs unlock by doing things in the world, not in a lab
      local is_trigger = safe(function() return tech.prototype.research_trigger ~= nil end, false)
      if is_trigger then status = "trigger"
      elseif tech.enabled then status = "available"
      else status = "locked" end
    end
    counts[status] = counts[status] + 1

    if want == "all" or want == status then
      local hit = true
      if search then hit = name:lower():find(search, 1, true) ~= nil end
      if hit then
        local prereqs, missing = {}, {}
        for pname, p in pairs(tech.prerequisites or {}) do
          prereqs[#prereqs + 1] = pname
          if not p.researched then missing[#missing + 1] = pname end
        end
        table.sort(prereqs)
        table.sort(missing)

        -- total bill: per-unit ingredients x unit count
        local count = safe(function() return tech.research_unit_count or 0 end, 0)
        local bill = {}
        for _, ing in ipairs(tech.research_unit_ingredients or {}) do
          bill[ing.name] = (ing.amount or 0) * count
        end
        -- per-unit energy: 60 J per second of lab work at speed 1
        local energy = safe(function() return tech.research_unit_energy or 0 end, 0)
        local level = safe(function() return tech.level or 1 end, 1)
        local infinite = safe(function() return tech.research_unit_count_formula ~= nil end, false)
        local order = safe(function()
          return tech.order or (tech.prototype and tech.prototype.order) or name
        end, name)

        -- what unlocks a trigger tech (mine-entity, craft-item, capture-spawner, ...)
        local trigger = safe(function()
          local tr = tech.prototype.research_trigger
          if not tr then return nil end
          local out = { type = tr.type }
          if tr.entity then out.entity = type(tr.entity) == "table" and tr.entity.name or tr.entity end
          if tr.item then out.item = type(tr.item) == "table" and tr.item.name or tr.item end
          if tr.count then out.count = tr.count end
          return out
        end, nil)

        techs[#techs + 1] = {
          trigger = trigger,
          name = name, label = label_of(name), status = status,
          order = order, level = level, infinite = infinite,
          prereqs = prereqs, missing = missing, bill = bill,
          unit_energy = energy, unit_time_s = math.floor(energy / 60 + 0.5),
        }
      end
    end
  end
  table.sort(techs, function(a, b)
    if a.order ~= b.order then return a.order < b.order end
    return a.name < b.name
  end)

  return {
    filter = want, search = search,
    current = current_name, progress = math.floor(progress * 100 + 0.5),
    queue = queue, counts = counts, techs = techs,
  }
end

function M.cancel_research(params)
  local name = params.technology
  if type(name) ~= "string" or name == "" then
    error('cancel_research needs a technology name, e.g. {"technology": "steel-processing"}')
  end

  local force = force_of_caller()

  local ok, tech = pcall(function() return force.technologies[name] end)
  if not ok or not tech then
    error("unknown technology: " .. name)
  end

  local queue = queue_of(force)
  local hits = {}
  for i, t in ipairs(queue) do
    if t.name == name then hits[#hits + 1] = i end
  end
  if #hits == 0 then
    if tech.researched then
      error("already researched: " .. name)
    end
    error(name .. " is not in the research queue")
  end

  -- one copy: the last (a level not started yet when an infinite tech is
  -- queued several times); all=true: every copy
  local remove = {}
  if params.all then
    for _, i in ipairs(hits) do remove[i] = true end
  else
    remove[hits[#hits]] = true
  end
  local cur = current_of(force)
  local head_removed = remove[1] and cur ~= nil and cur.name == name

  local new_queue = {}
  for i, t in ipairs(queue) do
    if not remove[i] then new_queue[#new_queue + 1] = t end
  end
  local after, dropped, restored, _, progress_before = write_queue(force, new_queue)

  local removed_count = 0
  for _ in pairs(remove) do removed_count = removed_count + 1 end
  local out = { removed = name, count = removed_count, queue = after }
  if #dropped > 0 then out.dropped = dropped end
  if restored then out.note = "research progress restored after the queue rewrite" end
  if head_removed then
    out.kept_progress = math.floor(progress_before * 100 + 0.5)
  end
  return out
end

return M
