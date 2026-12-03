local mod_gui = require("mod-gui")
local M = {}
local panel_name = "factorio_llm_use_engineers"
local open_name = "factorio_llm_use_open_engineers"
local close_name = "factorio_llm_use_close_engineers"
local map_name = "factorio_llm_use_show_engineer"

local function close(player)
  local panel = player.gui.screen[panel_name]
  if panel then panel.destroy() end
end

function M.ensure_button(player)
  if not player.gui then return end
  local bar = mod_gui.get_button_flow(player)
  if not bar[open_name] then
    bar.add{type = "button", name = open_name, style = mod_gui.button_style,
      caption = {"llm-engineers.title"}}
  end
end

local function location(member)
  if not member.alive then return {"llm-engineers.unknown-location"} end
  return {"", {"?", {"surface-name." .. member.surface}, member.surface}, "  ",
    string.format("(%.1f, %.1f)", member.position.x, member.position.y)}
end

local function action(member)
  if not member.alive then return {"llm-engineers.unavailable"} end
  if not member.action then return {"llm-engineers.idle"} end
  return {"?", {"llm-engineers.action-" .. member.action.type}, member.action.type}
end

local function add_row(table_gui, member)
  local row = table_gui.add{type = "button", caption = member.label, name = map_name .. "_" .. member.engineer,
    enabled = member.alive, tooltip = {"llm-engineers.show-on-map"},
    tags = {llm_panel_action = map_name, engineer = member.engineer}}
  row.style.horizontal_align = "left"
  local swatch = table_gui.add{type = "label", caption = "■", name = "color_" .. member.engineer}
  swatch.style.font = "default-bold"
  table_gui.add{type = "label", name = "location_" .. member.engineer}
  table_gui.add{type = "label", name = "action_" .. member.engineer}
end

function M.refresh(player, roster)
  local panel = player.gui.screen[panel_name]
  if not panel then return end
  local columns = panel.llm_body.llm_rows
  local visible = {}
  local ids = {}
  for _, member in ipairs(roster) do
    if member.force == player.force.name then
      visible[#visible + 1] = member
      ids[#ids + 1] = member.engineer
    end
  end
  local signature = table.concat(ids, "|")
  if signature ~= panel.tags.roster then
    panel.tags = {roster = signature}
    columns.clear()
    if #visible == 0 then
      columns.add{type = "label", caption = {"llm-engineers.empty"}}
    else
      for _, heading in ipairs({"name", "color", "location", "action"}) do
        columns.add{type = "label", caption = {"llm-engineers." .. heading}, style = "bold_label"}
      end
      for _, member in ipairs(visible) do add_row(columns, member) end
    end
  end
  for _, member in ipairs(visible) do
    local row = columns[map_name .. "_" .. member.engineer]
    row.caption, row.enabled = member.label, member.alive
    columns["color_" .. member.engineer].style.font_color = member.color or {r = 0.7, g = 0.7, b = 0.7}
    columns["location_" .. member.engineer].caption = location(member)
    local state = columns["action_" .. member.engineer]
    state.caption = action(member)
    state.tooltip = member.action and member.action.detail or nil
  end
end

function M.open(player, roster)
  local frame = player.gui.screen.add{type = "frame", name = panel_name, direction = "vertical",
    caption = {"llm-engineers.title"}}
  frame.force_auto_center()
  local body = frame.add{type = "scroll-pane", name = "llm_body", horizontal_scroll_policy = "never"}
  body.style.maximal_height = 450
  local rows = body.add{type = "table", name = "llm_rows", column_count = 4}
  rows.style.horizontal_spacing = 16
  rows.style.vertical_spacing = 6
  frame.add{type = "button", name = close_name, caption = {"gui.close"}}
  player.opened = frame
  M.refresh(player, roster)
end

local function show_on_map(player, character)
  if not character or not character.valid or character.health <= 0 or character.force ~= player.force then
    player.print({"llm-engineers.no-character"})
    return
  end
  local pos, surface = character.position, character.surface
  if not player.force.is_chunk_charted(surface, {math.floor(pos.x / 32), math.floor(pos.y / 32)}) then
    player.print({"llm-engineers.uncharted"})
    return
  end

  local se = remote.interfaces["space-exploration"]
  local zone = se and se.get_zone_from_surface_index and se.remote_view_start and
    remote.call("space-exploration", "get_zone_from_surface_index", {surface_index = surface.index})
  close(player)
  if zone then
    remote.call("space-exploration", "remote_view_start", {player = player, zone_name = zone.name, position = pos})
  else
    if se and player.surface ~= surface then
      player.print({"llm-engineers.se-surface"})
      return
    end
    player.set_controller{type = defines.controllers.remote, surface = surface, position = pos}
  end
  if player.controller_type == defines.controllers.remote and player.surface == surface then
    player.zoom = math.min(player.zoom, 0.2)
  end
end

function M.click(event, get_roster, get_character)
  local element = event.element
  if not element or not element.valid then return end
  local player = game.get_player(event.player_index)
  if not player then return end
  if element.name == open_name then
    if player.gui.screen[panel_name] then close(player) else M.open(player, get_roster()) end
  elseif element.name == close_name then
    close(player)
  elseif element.tags.llm_panel_action == map_name then
    local character = get_character(element.tags.engineer)
    show_on_map(player, character)
  end
end

function M.on_closed(event)
  if event.element and event.element.valid and event.element.name == panel_name then
    close(game.get_player(event.player_index))
  end
end

function M.is_open(player)
  return player.gui.screen[panel_name] ~= nil
end

return M
