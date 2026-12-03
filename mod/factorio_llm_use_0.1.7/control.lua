local agent = require("lib.agent")
local world = require("lib.world")
local blueprints = require("lib.blueprints")
local panel = require("lib.engineer_panel")
local measurement = require("lib.measurement")

local function state()
  storage.llm = storage.llm or {cache = {}, cache_order = {}}
  local s = storage.llm
  s.engineers = s.engineers or {}
  return s
end

local function engineer(s, id)
  if not id or id == "default" then return s end
  return assert(s.engineers[id], "Unknown engineer: " .. tostring(id))
end

local function each_engineer(fn, event)
  local s = state()
  fn(s, event)
  for _, member in pairs(s.engineers) do fn(member, event) end
end

local function summary(id, member)
  local character = member.agent
  local alive = character and character.valid and character.health > 0 or false
  return {engineer = id, label = member.label or "LLM engineer", alive = alive,
    color = alive and character.color or member.color,
    force = alive and character.force.name or "player",
    unit_number = alive and character.unit_number or nil,
    surface = alive and character.surface.name or nil, position = alive and character.position or nil,
    action = member.action and {id = member.action.id, type = member.action.type, detail = member.action.detail} or nil}
end

local operations = {}
for _, group in ipairs({agent.operations, world.operations, blueprints.operations, measurement.operations}) do
  for name, handler in pairs(group) do operations[name] = handler end
end
operations.ping = function(s)
  s.heartbeat = game.tick
  return {version = script.active_mods.factorio_llm_use, factorio_version = script.active_mods.base,
          connected_players = #game.connected_players, capabilities = operations.help(s)}
end
operations.help = function()
  local names = {}
  for name in pairs(operations) do names[#names + 1] = name end
  table.sort(names)
  return names
end

operations.list_engineers = function()
  local s = state()
  local ids = {}
  for id in pairs(s.engineers) do ids[#ids + 1] = id end
  table.sort(ids)
  local out = {summary("default", s)}
  for _, id in ipairs(ids) do out[#out + 1] = summary(id, s.engineers[id]) end
  return {engineers = out}
end

operations.create_engineer = function(_, p)
  local id = p.engineer_id
  assert(type(id) == "string" and #id <= 32 and id:match("^[a-z][a-z0-9_-]*$") and id ~= "default",
    "Choose a unique engineer ID with 1–32 lowercase letters, digits, underscores or hyphens")
  assert(not p.label or (type(p.label) == "string" and #p.label <= 64), "Label is too long")
  local s = state()
  local member = s.engineers[id]
  if not member then
    member = {label = p.label or "LLM engineer: " .. id}
    s.engineers[id] = member
    agent.initialize(member)
  end
  return summary(id, member)
end

operations.follow_engineer = function(s, p)
  assert(type(p.leader) == "string" and p.leader ~= "", "A leader ID is required")
  return agent.follow_character(s, p, engineer(state(), p.leader).agent)
end

commands.add_command("llm-use", "Factorio LLM Use RCON bridge", function(command)
  if command.player_index then return end
  local request = helpers.json_to_table(command.parameter or "")
  if type(request) ~= "table" or type(request.id) ~= "string" then
    rcon.print(helpers.table_to_json({ok = false, error = "Invalid request"}))
    return
  end
  local s = state()
  local params = type(request.params) == "table" and request.params or {}
  local id = params.engineer or "default"
  local key = id == "default" and request.id or (tostring(id) .. ":" .. request.id)
  local cached = s.cache[key]
  if cached then rcon.print(cached) return end
  local handler = operations[request.operation]
  local ok, result = pcall(function()
    assert(handler, "Unknown operation: " .. tostring(request.operation))
    assert(type(id) == "string", "Engineer ID must be a string")
    local member = engineer(s, id)
    member.heartbeat = game.tick
    return handler(member, params)
  end)
  local encoded, response = pcall(helpers.table_to_json, {id = request.id, ok = ok, tick = game.tick,
    result = ok and result or nil, error = not ok and tostring(result) or nil})
  if not encoded then
    response = helpers.table_to_json({id = request.id, ok = false, tick = game.tick,
      error = "Result could not be serialized; inspect actual state before retrying: " .. tostring(response)})
  end
  s.cache[key] = response
  s.cache_order[#s.cache_order + 1] = key
  if #s.cache_order > 512 then
    s.cache[table.remove(s.cache_order, 1)] = nil
  end
  rcon.print(response)
end)

local function initialize()
  each_engineer(agent.initialize)
  for _, player in pairs(game.players) do panel.ensure_button(player) end
end

script.on_init(initialize)
script.on_configuration_changed(initialize)
script.on_event(defines.events.on_player_joined_game, function(event)
  panel.ensure_button(game.get_player(event.player_index))
end)
script.on_event(defines.events.on_gui_click, function(event)
  panel.click(event, function() return operations.list_engineers().engineers end, function(id)
    local s = state()
    local member = id == "default" and s or s.engineers[id]
    return member and member.agent
  end)
end)
script.on_event(defines.events.on_gui_closed, panel.on_closed)
script.on_nth_tick(30, function()
  local roster
  for _, player in pairs(game.connected_players) do
    if panel.is_open(player) then
      roster = roster or operations.list_engineers().engineers
      panel.refresh(player, roster)
    end
  end
end)
script.on_event(defines.events.on_tick, function()
  each_engineer(function(s)
    agent.tick(s)
    measurement.tick(s)
  end)
end)
script.on_event(defines.events.on_entity_died, function(event)
  each_engineer(agent.entity_died, event)
end, {{filter = "type", type = "character"}})
script.on_event(defines.events.on_script_path_request_finished, function(event)
  each_engineer(agent.path_finished, event)
end)

remote.add_interface("factorio_llm_use", {
  get_agent = function(id) return engineer(state(), id).agent end,
  invoke = function(operation, params)
    assert(operations[operation], "Unknown operation")
    params = params or {}
    local member = engineer(state(), params.engineer)
    member.heartbeat = game.tick
    return operations[operation](member, params)
  end
})
