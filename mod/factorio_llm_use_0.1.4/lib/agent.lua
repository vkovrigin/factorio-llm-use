local world = require("lib.world")
local M = {operations = {}}

local RESPAWN_DELAY = 5 * 60
local RESPAWN_RETRY = 60
local FOLLOW_REPATH = 30

local function is_alive(s)
  return s.agent and s.agent.valid and s.agent.health > 0
end

local function alive(s)
  assert(is_alive(s), "AI character is absent or dead; waiting for respawn or use respawn_agent")
  return s.agent
end

local function clear_marker(s)
  if s.marker and s.marker.valid then s.marker.destroy() end
  s.marker = nil
end

local function update_marker(s)
  local a = s.agent
  local pos = a.position
  if not a.force.is_chunk_charted(a.surface, {math.floor(pos.x / 32), math.floor(pos.y / 32)}) then
    clear_marker(s)
    return
  end
  local label = s.label or "LLM engineer"
  if s.marker and s.marker.valid and s.marker.surface == a.surface and s.marker.force == a.force then
    if s.marker.text ~= label then s.marker.text = label end
    if s.marker.position.x ~= pos.x or s.marker.position.y ~= pos.y then s.marker.position = pos end
  else
    clear_marker(s)
    s.marker = a.force.add_chart_tag(a.surface,
      {position = pos, text = label, icon = {type = "virtual", name = "signal-info"}})
  end
end

local function stop(s, status, detail)
  if is_alive(s) then
    s.agent.walking_state = {walking = false, direction = defines.direction.north}
    s.agent.mining_state = {mining = false}
    s.agent.shooting_state = {state = defines.shooting.not_shooting, position = s.agent.position}
    if s.action and s.action.type == "craft" and status ~= "succeeded" then
      local queue = s.agent.crafting_queue or {}
      for i = #queue, 1, -1 do
        s.agent.cancel_crafting{index = i, count = queue[i].count}
      end
    end
  end
  if s.action then
    s.action.status, s.action.detail = status, detail
    s.action.finished_tick = game.tick
    s.last_action = s.action
    s.action = nil
  end
end

local function spawn(s)
  local surface = game.surfaces.nauvis or game.surfaces[1]
  local force = game.forces.player
  if not surface or not force then return nil, "Player force or spawn surface is unavailable" end
  local pos = surface.find_non_colliding_position("character", force.get_spawn_position(surface), 32, 0.5)
  if not pos then return nil, "No free space for the AI character near spawn" end
  local character = surface.create_entity{name = "character", position = pos, force = force}
  if not character then return nil, "Could not create AI character" end
  character.name_tag = s.label or "LLM engineer"
  if s.color then character.color = s.color end
  s.agent, s.spawned = character, true
  s.respawn_tick, s.respawn_error = nil, nil
  return character
end

local function schedule_respawn(s)
  stop(s, "failed", "Character died")
  clear_marker(s)
  -- Do not touch inventories, corpses, loot or player controllers. All callers
  -- resolve this shared reference again after the empty replacement is created.
  s.agent = nil
  s.respawn_tick = s.respawn_tick or (game.tick + RESPAWN_DELAY)
end

function M.entity_died(s, event)
  if event.entity == s.agent then schedule_respawn(s) end
end

function M.initialize(s)
  if is_alive(s) then
    s.spawned = true
    s.respawn_tick, s.respawn_error = nil, nil
  elseif s.spawned or s.respawn_tick then
    -- Existing saves can contain spawned=true with an invalid character.
    schedule_respawn(s)
  else
    local character, err = spawn(s)
    if not character then
      s.spawned, s.respawn_error = true, err
      s.respawn_tick = game.tick + RESPAWN_RETRY
    end
  end
end

M.operations.respawn_agent = function(s)
  if is_alive(s) then
    return {respawned = false, unit_number = s.agent.unit_number,
            surface = s.agent.surface.name, position = s.agent.position}
  end
  schedule_respawn(s)
  local character, err = spawn(s)
  if not character then
    s.respawn_error, s.respawn_tick = err, game.tick + RESPAWN_RETRY
    error(err .. "; automatic retry in 60 game ticks")
  end
  return {respawned = true, unit_number = character.unit_number,
          surface = character.surface.name, position = character.position}
end

local function distance(a, b)
  return math.sqrt((a.x - b.x)^2 + (a.y - b.y)^2)
end

local function target(s, p)
  local character = alive(s)
  local entity
  if p.unit_number then entity = world.target(s, p) end
  if not entity and p.position then
    local surface = game.surfaces[p.surface or character.surface.name]
    assert(surface, "Unknown surface")
    if p.name then entity = surface.find_entity(p.name, p.position)
    else
      for _, candidate in pairs(surface.find_entities_filtered{position = p.position}) do
        if candidate ~= character and candidate.type ~= "resource" then entity = candidate break end
        if candidate ~= character then entity = candidate end
      end
    end
  end
  assert(entity and entity.valid, "Target no longer exists")
  assert(entity.surface == character.surface, "Target is on another surface")
  assert(character.can_reach_entity(entity), "Target is outside interaction reach")
  return entity, character
end

local function new_action(s, kind, p)
  assert(not s.action, "Another action is running; inspect or cancel it first")
  local timeout = p.timeout or 120
  assert(type(timeout) == "number" and timeout > 0 and timeout < math.huge,
    "timeout must be a positive finite duration")
  return {type = kind, status = "running", started_tick = game.tick,
    deadline = game.tick + 60 * timeout}
end

local function start_action(s, action)
  s.next_action = (s.next_action or 0) + 1
  action.id = tostring(s.next_action)
  s.action = action
  return {action_id = action.id, status = action.status}
end

M.operations.agent_status = function(s)
  local a = alive(s)
  return {unit_number = a.unit_number, surface = a.surface.name, position = a.position,
          health = a.health, name = a.name_tag, color = a.color,
          vehicle = a.vehicle and {name = a.vehicle.name, unit_number = a.vehicle.unit_number} or nil,
          inventory = a.get_main_inventory().get_contents(),
          crafting_queue = a.crafting_queue,
          action = s.action and {id = s.action.id, type = s.action.type, status = s.action.status} or nil,
          last_action = s.last_action and {id = s.last_action.id, type = s.last_action.type,
                          status = s.last_action.status, detail = s.last_action.detail} or nil}
end

M.operations.configure_engineer = function(s, p)
  assert(p.label or p.color, "Provide a name or color")
  if p.label then
    assert(type(p.label) == "string" and #p.label <= 64 and p.label:find("%S") and
      not p.label:find("[%c%[%]]"), "Name must be plain text up to 64 bytes")
  end
  if p.color then
    assert(type(p.color) == "table", "Color must provide r, g and b")
    for _, channel in ipairs({"r", "g", "b"}) do
      local value = p.color[channel]
      assert(type(value) == "number" and value >= 0 and value <= 1,
        "Color channels must be between 0 and 1")
    end
  end
  local a = alive(s)
  if p.label then s.label = p.label a.name_tag = p.label end
  if p.color then
    s.color = {r = p.color.r, g = p.color.g, b = p.color.b, a = 1}
    a.color = s.color
  end
  update_marker(s)
  return {name = a.name_tag, color = a.color}
end

local function request_path(a, action)
  action.path, action.path_index = nil, nil
  action.path_request = a.surface.request_path{
    bounding_box = a.prototype.collision_box, collision_mask = a.prototype.collision_mask,
    start = a.position, goal = action.goal, force = a.force, radius = action.within,
    entity_to_ignore = a, pathfind_flags = {prefer_straight_paths = true}
  }
end

M.operations.move_to = function(s, p)
  local a = alive(s)
  assert(not p.surface or p.surface == a.surface.name, "Movement cannot teleport between surfaces")
  assert(type(p.x) == "number" and type(p.y) == "number", "A numeric x/y position is required")
  local action = new_action(s, "move", p)
  action.goal, action.within = {x = p.x, y = p.y}, p.within or 0.5
  assert(type(action.within) == "number" and action.within > 0 and action.within < math.huge,
    "within must be positive and finite")
  assert(not a.vehicle, "Disembark before walking")
  request_path(a, action)
  return start_action(s, action)
end

M.operations.follow_player = function(s, p)
  local player = assert(game.get_player(p.player), "Unknown player")
  assert(player.connected and player.character, "The player needs a connected character")
  return M.follow_character(s, p, player.character, player.index)
end

function M.follow_character(s, p, character, player_index)
  local a = alive(s)
  assert(not a.vehicle, "Disembark before following on foot")
  assert(character and character.valid and character ~= a, "A different living character is required")
  local within = p.distance or 3
  assert(type(within) == "number" and within >= 1 and within <= 32, "Distance must be between 1 and 32")
  local action = new_action(s, "follow", p)
  action.player_index, action.leader, action.within = player_index, character, within
  return start_action(s, action)
end

function M.path_finished(s, e)
  local action = s.action
  if not action or e.id ~= action.path_request then return end
  action.path_request = nil
  if e.path and #e.path > 0 then
    action.path, action.path_index = e.path, 1
  elseif action.type == "follow" then
    action.path, action.detail = nil, e.try_again_later and "Pathfinder is busy" or "Waiting for a route"
  else stop(s, "failed", e.try_again_later and "Pathfinder is busy" or "No path") end
end

local function stop_walking(a)
  a.walking_state = {walking = false, direction = defines.direction.north}
end

local function walk(a, action)
  if not action.path then return end
  local waypoint = action.path[action.path_index]
  if waypoint and distance(a.position, waypoint.position) < 0.4 then
    action.path_index = action.path_index + 1
    waypoint = action.path[action.path_index]
  end
  local pos = waypoint and waypoint.position or action.goal
  local angle = math.atan2(pos.x - a.position.x, a.position.y - pos.y)
  local direction = (math.floor(angle / (math.pi / 4) + 0.5) * 2) % 16
  a.walking_state = {walking = true, direction = direction}
end

local function follow(s, a, action)
  local character = action.leader
  if action.player_index then
    local player = game.get_player(action.player_index)
    character = player and player.connected and player.character
  end
  if not character or not character.valid then
    stop(s, "failed", "The leader is no longer available") return
  end
  if character.surface ~= a.surface or a.vehicle or distance(a.position, character.position) <= action.within then
    stop_walking(a)
    action.path, action.path_request = nil, nil
    action.detail = character.surface ~= a.surface and "Waiting for the leader on this surface" or nil
    return
  end
  local surface_changed = action.path_surface ~= a.surface.index
  if surface_changed then action.path, action.path_request = nil, nil end
  if not action.path_request and game.tick >= (action.repath_tick or 0) and
    (surface_changed or not action.path or distance(action.goal, character.position) >= 2 or
      game.tick >= action.repath_tick + 90) then
    action.goal, action.path_surface = character.position, a.surface.index
    action.repath_tick, action.detail = game.tick + FOLLOW_REPATH, nil
    stop_walking(a)
    request_path(a, action)
  end
  walk(a, action)
end

local driver_only = {locomotive = true, ["cargo-wagon"] = true, ["fluid-wagon"] = true,
  ["artillery-wagon"] = true}
local passenger_types = {car = true, ["spider-vehicle"] = true, ["cargo-pod"] = true}
local se_silo, se_seat = "se-rocket-launch-pad", "se-rocket-launch-pad-_-seat"

M.operations.board_transport = function(s, p)
  assert(not s.action, "Cancel the current action before boarding")
  local vehicle, a = target(s, p)
  assert(not a.vehicle and vehicle.force == a.force, "Engineer must be on foot near friendly transport")
  local role = p.seat
  if vehicle.name == se_silo then
    local pos = vehicle.position
    local seats = vehicle.surface.find_entities_filtered{name = se_seat, force = a.force,
      area = {{pos.x - 2.2, pos.y + 4.7}, {pos.x + 2.2, pos.y + 5.1}}}
    vehicle = nil
    for _, seat in ipairs(seats) do
      if not seat.get_passenger() and a.can_reach_entity(seat) then vehicle = seat break end
    end
    assert(vehicle, "Move near a free cargo rocket seat on the south side of the silo")
    assert(not role or role == "passenger", "Cargo rockets use passenger seats")
  end
  role = role or (driver_only[vehicle.type] and "driver" or "passenger")
  if role == "driver" then
    assert((driver_only[vehicle.type] or vehicle.type == "car" or vehicle.type == "spider-vehicle")
      and not vehicle.get_driver(), "This vehicle has no free driver seat")
    vehicle.set_driver(a)
  else
    assert(role == "passenger" and passenger_types[vehicle.type] and not vehicle.get_passenger(),
      "This vehicle has no free passenger seat")
    vehicle.set_passenger(a)
  end
  assert(a.vehicle == vehicle, "The engine refused boarding")
  return {vehicle = vehicle.name, unit_number = vehicle.unit_number, seat = role}
end

M.operations.disembark_transport = function(s)
  assert(not s.action, "Cancel the current action before disembarking")
  local a = alive(s)
  local vehicle = assert(a.vehicle, "Engineer is already on foot")
  assert(vehicle.name ~= "se-character-_-seat", "Wait for the current flight to land")
  if passenger_types[vehicle.type] and vehicle.get_passenger() == a then
    vehicle.set_passenger(nil)
  elseif driver_only[vehicle.type] or
    ((vehicle.type == "car" or vehicle.type == "spider-vehicle") and vehicle.get_driver() == a) then
    vehicle.set_driver(nil)
  else
    error("Unsupported vehicle seat")
  end
  assert(not a.vehicle, "No safe place to disembark")
  return {surface = a.surface.name, position = a.position}
end

M.operations.wait_for_arrival = function(s, p)
  alive(s)
  assert(type(p.destination) == "string" and p.destination:find("%S"), "A destination surface is required")
  local action = new_action(s, "travel", p)
  action.destination = p.destination
  return start_action(s, action)
end

M.operations.set_circuit_signal = function(s, p)
  local e, a = target(s, p)
  assert(e.type == "constant-combinator" and e.force == a.force, "Target must be a friendly constant combinator")
  assert(prototypes.virtual_signal[p.signal], "Unknown virtual signal")
  assert(type(p.value) == "number" and p.value % 1 == 0 and p.value >= -2147483648 and p.value <= 2147483647,
    "Signal value must be a signed 32-bit integer")
  local index, slot = p.section or 1, p.slot or 1
  assert(index >= 1 and index % 1 == 0 and slot >= 1 and slot <= 1000 and slot % 1 == 0,
    "Invalid combinator section or slot")
  local control = e.get_or_create_control_behavior()
  local section = assert(control.get_section(index), "Select an existing combinator section")
  assert(section.group == "", "Use an unnamed section to avoid changing a shared group")
  section.set_slot(slot, {value = {type = "virtual", name = p.signal, quality = "normal"}, min = p.value})
  return {signal = p.signal, value = p.value, section = index, slot = slot}
end

M.operations.transport_capabilities = function()
  local se = script.active_mods["space-exploration"]
  local out = {vehicle_seats = true, destination_tracking = true, circuit_signals = true}
  if se then
    out.space_exploration = {version = se, cargo_rocket_seats = prototypes.entity[se_seat] ~= nil,
      cargo_rocket_launch_signal = "signal-green", spaceship_launch_signal = "se-spaceship-launch"}
  end
  return out
end

M.operations.mine_entity = function(s, p)
  local e, a = target(s, p)
  assert(e.force == a.force or e.force.name == "neutral", "Cannot mine another force's entity")
  local action = new_action(s, "mine", p)
  action.target, action.count = e, p.count or 1
  action.start_count = a.get_main_inventory().get_item_count()
  return start_action(s, action)
end

M.operations.craft = function(s, p)
  local a = alive(s)
  local action = new_action(s, "craft", p)
  assert(a.force.recipes[p.recipe] and a.force.recipes[p.recipe].enabled, "Recipe is unavailable")
  local count = p.count or 1
  assert(count > 0 and count % 1 == 0, "count must be a positive integer")
  local queued = a.begin_crafting{recipe = p.recipe, count = count, quality = p.quality}
  assert(queued > 0, "Missing crafting ingredients")
  action.recipe, action.count = p.recipe, queued
  local result = start_action(s, action)
  result.queued = queued
  return result
end

M.operations.action_status = function(s, p)
  for _, action in ipairs({s.action or false, s.last_action or false}) do
    if action and (not p.action_id or action.id == p.action_id) then
      return {action_id = action.id, type = action.type, status = action.status,
              detail = action.detail, started_tick = action.started_tick,
              finished_tick = action.finished_tick}
    end
  end
  return {status = "unknown"}
end

M.operations.cancel_action = function(s)
  alive(s)
  stop(s, "cancelled", "Cancelled by caller")
  return {status = "cancelled"}
end

M.operations.place_entity = function(s, p)
  local a = alive(s)
  assert(not s.action, "Another action is running")
  local item = assert(prototypes.item[p.item], "Unknown item prototype")
  local prototype = assert(item.place_result, "Item does not place an entity; use native blueprints for tiles")
  local pos = assert(p.position, "position is required")
  assert(distance(a.position, pos) <= a.build_distance, "Position is outside building reach")
  local quality = p.quality or "normal"
  local stack = {name = p.item, count = 1, quality = quality}
  assert(a.get_item_count(stack) > 0, "Item is missing from the AI inventory")
  local args = {name = prototype.name, position = pos, force = a.force,
                direction = p.direction or 0, quality = quality}
  if p.underground_type then args.type = p.underground_type end
  assert(a.surface.can_place_entity(args), "Placement is blocked")
  assert(a.remove_item(stack) == 1, "Could not reserve the construction item")
  args.raise_built = true
  local ok, entity = pcall(a.surface.create_entity, args)
  if not ok or not entity then
    a.insert(stack)
    error(ok and "Placement failed; item returned" or tostring(entity))
  end
  world.remember(s, entity)
  return {unit_number = entity.unit_number, name = entity.name, position = entity.position,
          quality = entity.quality.name}
end

local function inventory(entity, index)
  if not index then return assert(entity.get_main_inventory(), "No main inventory") end
  local id = type(index) == "number" and index or defines.inventory[index]
  assert(id, "Unknown inventory index")
  return assert(entity.get_inventory(id), "This entity has no such inventory")
end

M.operations.entity_inventory = function(s, p)
  local e = target(s, p)
  local inv = inventory(e, p.inventory)
  return {contents = inv.get_contents(), slots = #inv, empty_slots = inv.count_empty_stacks()}
end

M.operations.transfer_items = function(s, p)
  assert(not s.action, "Another action is running")
  local e, a = target(s, p)
  local entity_inv, agent_inv = inventory(e, p.inventory), a.get_main_inventory()
  local source, destination = agent_inv, entity_inv
  if p.direction == "from_entity" then source, destination = entity_inv, agent_inv
  else assert(p.direction == "to_entity", "direction must be to_entity or from_entity") end
  assert(type(p.count) == "number" and p.count > 0 and p.count % 1 == 0, "Invalid count")
  assert(source ~= destination, "Source and destination are the same inventory")
  assert(prototypes.item[p.item], "Unknown item prototype")
  local quality = p.quality or "normal"
  assert(prototypes.quality[quality], "Unknown quality prototype")
  local item = {name = p.item, quality = quality}
  local transferred, temporary = 0, nil
  for i = 1, #source do
    if transferred == p.count then break end
    local stack = source[i]
    if stack.valid_for_read and stack.name == item.name and stack.quality.name == quality then
      local amount = math.min(stack.count, p.count - transferred)
      local candidate = stack
      if amount < stack.count then
        temporary = temporary or game.create_inventory(2)
        local copy = temporary[1]
        assert(copy.set_stack(stack), "Could not copy the source stack")
        candidate = temporary[2]
        assert(candidate.transfer_stack(copy, amount), "Could not split the source stack")
      end
      local inserted = destination.insert(candidate)
      transferred = transferred + inserted
      if inserted == stack.count then stack.clear()
      elseif inserted > 0 then
        temporary = temporary or game.create_inventory(2)
        local removed = temporary[1]
        removed.clear()
        assert(removed.transfer_stack(stack, inserted), "Could not remove the inserted items")
        removed.clear()
      end
      if candidate ~= stack then candidate.clear() end
    end
  end
  if temporary then temporary.destroy() end
  return {transferred = transferred, source_count = source.get_item_count(item),
          destination_count = destination.get_item_count(item)}
end

M.operations.configure_entity = function(s, p)
  local e, a = target(s, p)
  assert(e.force == a.force, "Cannot configure another force's entity")
  if p.recipe then e.set_recipe(p.recipe, p.quality) end
  if p.rotate then e.rotate{reverse = p.reverse or false} end
  if p.direction then e.direction = p.direction end
  if p.station_name then assert(e.type == "train-stop", "Target is not a station") e.backer_name = p.station_name end
  if p.control_parameters then
    local control = assert(e.get_or_create_control_behavior(), "Entity has no control behavior")
    control.parameters = p.control_parameters
  end
  return {name = e.name, position = e.position, direction = e.direction}
end

M.operations.shoot_at = function(s, p)
  alive(s)
  local action = new_action(s, "shoot", p)
  action.goal = assert(p.position, "position is required")
  action.deadline = game.tick + 60 * math.min(p.seconds or 2, 30)
  return start_action(s, action)
end

function M.tick(s)
  if not s.spawned and not s.respawn_tick then M.initialize(s) end
  if not is_alive(s) then
    schedule_respawn(s)
    if game.tick >= s.respawn_tick then
      local character, err = spawn(s)
      if not character then
        s.respawn_error, s.respawn_tick = err, game.tick + RESPAWN_RETRY
      end
    end
    return
  end
  if game.tick % 30 == 0 then update_marker(s) end
  local action = s.action
  if not action then return end
  local a = s.agent
  if game.tick - (s.heartbeat or action.started_tick) > 600 then
    stop(s, "cancelled", "Controller heartbeat expired") return
  end
  if game.tick > action.deadline then
    stop(s, action.type == "shoot" and "succeeded" or "failed", "Action time elapsed") return
  end
  if action.type == "move" then
    if distance(a.position, action.goal) <= action.within then stop(s, "succeeded") return end
    walk(a, action)
  elseif action.type == "follow" then
    follow(s, a, action)
  elseif action.type == "travel" then
    local in_rocket = a.vehicle and a.vehicle.name == "se-character-_-seat"
    if a.surface.name == action.destination and not in_rocket then
      stop(s, "succeeded", "Reached " .. a.surface.name)
    end
  elseif action.type == "mine" then
    if not action.target.valid or a.get_main_inventory().get_item_count() >= action.start_count + action.count then
      stop(s, "succeeded") return
    end
    if not a.can_reach_entity(action.target) then stop(s, "failed", "Target moved out of reach") return end
    a.selected = action.target
    a.mining_state = {mining = true, position = action.target.position}
  elseif action.type == "craft" then
    if not a.crafting_queue or #a.crafting_queue == 0 then stop(s, "succeeded") end
  elseif action.type == "shoot" then
    a.shooting_state = {state = defines.shooting.shooting_enemies, position = action.goal}
  end
end

return M
