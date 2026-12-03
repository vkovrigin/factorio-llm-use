local world = require("lib.world")
local M = {operations = {}}
local wire_ids = {red = defines.wire_connector_id.circuit_red, green = defines.wire_connector_id.circuit_green}
local pulse = defines.control_behavior.transport_belt.content_read_mode.pulse

local function belt_is_pulsing(entity)
  local control = entity.type == "transport-belt" and entity.get_control_behavior()
  return control and control.read_contents and control.read_contents_mode == pulse
end

local function is_dedicated_belt_wire(entity, wire_id)
  local connector = entity.get_wire_connector(wire_id, false)
  if not connector then return false end
  local queue, seen = {connector}, {}
  local i = 1
  while i <= #queue do
    local current = queue[i]
    local owner = current.owner
    local key = owner.unit_number or owner
    if not seen[key] then
      if owner ~= entity and owner.type ~= "electric-pole" then return false end
      seen[key] = true
      for _, wire in ipairs(current.real_connections) do queue[#queue + 1] = wire.target end
      if #queue > 256 then return false end
    end
    i = i + 1
  end
  return #queue > 1
end

local function state(s)
  s.measurements = s.measurements or {next_id = 0, active = {}, recent = {}, history = {}}
  return s.measurements
end

local function report(measurement)
  local totals = {}
  for _, signal in pairs(measurement.totals) do
    totals[#totals + 1] = {type = signal.type, name = signal.name, quality = signal.quality,
      count = signal.count,
      per_game_minute = measurement.sampled_ticks > 0 and signal.count * 3600 / measurement.sampled_ticks or nil}
  end
  table.sort(totals, function(a, b)
    if a.type ~= b.type then return a.type < b.type end
    if a.name ~= b.name then return a.name < b.name end
    return a.quality < b.quality
  end)
  return {measurement_id = measurement.id, status = measurement.status, detail = measurement.detail,
    source = measurement.source, wire = measurement.wire, scope = measurement.scope,
    network_id = measurement.network_id, first_tick = measurement.first_tick,
    last_tick = measurement.sampled_ticks > 0 and measurement.first_tick + measurement.sampled_ticks - 1 or nil,
    duration_ticks = measurement.duration_ticks, sampled_ticks = measurement.sampled_ticks,
    totals = totals}
end

local function finish(data, measurement, status, detail)
  measurement.status, measurement.detail, measurement.entity = status, detail, nil
  data.active[measurement.id] = nil
  data.recent[measurement.id] = measurement
  data.history[#data.history + 1] = measurement.id
  if #data.history > 16 then data.recent[table.remove(data.history, 1)] = nil end
end

M.operations.start_circuit_measurement = function(s, p)
  local duration = p.duration_ticks or 600
  assert(type(duration) == "number" and duration % 1 == 0 and duration >= 1 and duration <= 36000,
    "duration_ticks must be an integer between 1 and 36000")
  local wire = p.wire or "red"
  local wire_id = assert(wire_ids[wire], "Wire must be red or green")
  local scope = p.scope or "belt"
  assert(scope == "belt" or scope == "network", "Scope must be belt or network")
  local entity = world.target(s, p)
  local network = assert(entity.get_circuit_network(wire_id), "No circuit network on the selected wire")
  if scope == "belt" then
    assert(belt_is_pulsing(entity), "Enable Pulse read mode on the belt")
    assert(is_dedicated_belt_wire(entity, wire_id),
      "Use a wire connected only to the measured belt and poles, or explicitly measure the whole network")
  end

  local data = state(s)
  local active = 0
  for _ in pairs(data.active) do active = active + 1 end
  assert(active < 8, "This engineer already has eight active measurements")
  data.next_id = data.next_id + 1
  local id = tostring(data.next_id)
  local measurement = {id = id, status = "running", source = world.reference(entity), entity = entity,
    wire = wire, scope = scope, network_id = network.network_id, circuit_count = network.connected_circuit_count,
    first_tick = game.tick + 1, duration_ticks = duration, sampled_ticks = 0, totals = {}}
  data.active[id] = measurement
  return report(measurement)
end

M.operations.get_measurement = function(s, p)
  local data = state(s)
  return report(assert(data.active[p.measurement_id] or data.recent[p.measurement_id], "Unknown measurement"))
end

M.operations.cancel_measurement = function(s, p)
  local data = state(s)
  local measurement = assert(data.active[p.measurement_id] or data.recent[p.measurement_id], "Unknown measurement")
  if measurement.status == "running" then finish(data, measurement, "cancelled", "Cancelled by caller") end
  return report(measurement)
end

local function sample(data, measurement)
  local entity = measurement.entity
  local wire_id = wire_ids[measurement.wire]
  local network = entity.valid and entity.get_circuit_network(wire_id)
  if not network or network.network_id ~= measurement.network_id or
      network.connected_circuit_count ~= measurement.circuit_count then
    finish(data, measurement, "failed", "The selected circuit network changed")
    return
  end
  if measurement.scope == "belt" and (not belt_is_pulsing(entity) or
      not is_dedicated_belt_wire(entity, wire_id)) then
    finish(data, measurement, "failed", "The belt pulse configuration or wire changed")
    return
  end
  for _, value in ipairs(network.signals or {}) do
    local signal = value.signal
    local kind, quality = signal.type or "item", signal.quality or "normal"
    if measurement.scope == "network" or kind == "item" then
      local key = kind .. ":" .. signal.name .. ":" .. quality
      local total = measurement.totals[key]
      if not total then
        total = {type = kind, name = signal.name, quality = quality, count = 0}
        measurement.totals[key] = total
      end
      total.count = total.count + value.count
    end
  end
  measurement.sampled_ticks = measurement.sampled_ticks + 1
  if measurement.sampled_ticks == measurement.duration_ticks then
    finish(data, measurement, "succeeded")
  end
end

function M.tick(s)
  local data = s.measurements
  if not data then return end
  for _, measurement in pairs(data.active) do
    if game.tick > measurement.first_tick then sample(data, measurement) end
  end
end

return M
