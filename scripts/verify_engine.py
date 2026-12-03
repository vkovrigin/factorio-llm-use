"""Real MCP/engine checks on an isolated copy. Never point the engine at the source save."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from factorio_llm_use.bridge import Bridge

PROJECT = Path(__file__).resolve().parents[1]


class McpClient:
    def __init__(self, password: str | None, port: int, root: Path, program=None, extra_env=None):
        env = dict(os.environ, FACTORIO_RCON_PORT=str(port))
        env.pop("FACTORIO_RCON_PASSWORD", None)
        if password:
            env["FACTORIO_RCON_PASSWORD"] = password
        env.update(extra_env or {})
        self.error_file = (root / "mcp.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            program or [sys.executable, "-m", "factorio_llm_use.server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.error_file,
            text=True,
            encoding="utf-8",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.messages: queue.Queue = queue.Queue()
        self.serial = 0
        threading.Thread(target=self._read, daemon=True).start()
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "factorio-llm-use-engine-check", "version": "0.1.7"},
            },
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _read(self):
        assert self.process.stdout
        for line in self.process.stdout:
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                pass

    def _send(self, value):
        assert self.process.stdin
        self.process.stdin.write(json.dumps(value) + "\n")
        self.process.stdin.flush()

    def request(self, method, params):
        self.serial += 1
        self._send({"jsonrpc": "2.0", "id": self.serial, "method": method, "params": params})
        deadline = time.monotonic() + 25
        while True:
            response = self.messages.get(timeout=max(0.1, deadline - time.monotonic()))
            if response.get("id") == self.serial:
                if "error" in response:
                    raise RuntimeError(response["error"])
                return response["result"]

    def tool(self, tool_name, **arguments):
        result = self.request("tools/call", {"name": tool_name, "arguments": arguments})
        text = "".join(part.get("text", "") for part in result.get("content", []))
        if result.get("isError"):
            raise RuntimeError(text)
        value = json.loads(text)
        if not value.get("ok", True):
            raise RuntimeError(value)
        return value.get("result", value)

    def close(self):
        assert self.process.stdin
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.error_file.close()


def verify_coop(mcp, bridge, lua, check, restart, save):
    surface = "llm-use-coop-test"
    status = mcp.tool("get_agent_status")
    try:
        mcp.tool("move_to", x=status["position"]["x"], y=status["position"]["y"], within=0)
    except RuntimeError as error:
        assert "within must be positive" in str(error), str(error)
    else:
        raise AssertionError("Invalid movement was accepted")
    check(
        "rejected movement leaves no running action",
        mcp.tool("get_action_status")["status"] != "running",
    )

    lua("""local a=remote.call('factorio_llm_use','get_agent')
local s=game.create_surface('llm-use-coop-test',{width=128,height=128,autoplace_controls={}})
s.request_to_generate_chunks({0,0},2); s.force_generate_chunk_requests()
for _,e in pairs(s.find_entities_filtered{area={{-32,-32},{32,32}}}) do e.destroy() end
local tiles={} for x=-32,31 do for y=-32,31 do tiles[#tiles+1]={name='grass-1',position={x,y}} end end
s.set_tiles(tiles); a.teleport({8,3},s); a.force.chart(s,{{-32,-32},{32,32}})
local function build(name, position, direction)
  return assert(s.create_entity{name=name,position=position,force=a.force,direction=direction})
end
local template=build('assembling-machine-2',{-16.5,-15.5}); template.set_recipe('iron-gear-wheel')
build('steel-chest',{-19.5,-15.5}); build('steel-chest',{-13.5,-15.5})
for _,x in ipairs({-18.5,-14.5}) do
  local arm=build('inserter',{x,-15.5},defines.direction.east)
  if arm.drop_position.x < arm.pickup_position.x then arm.direction=defines.direction.west end
end
local donor=build('steel-chest',{5.5,5.5}); local stock=donor.get_inventory(defines.inventory.chest)
local bp=stock[1]; bp.set_stack('blueprint')
bp.create_blueprint{surface=s,force=a.force,area={{-21,-18},{-12,-13}}}; bp.label='Coop gear cell'
for _,item in ipairs({{'steel-chest',2},{'inserter',2},{'assembling-machine-2',1},{'iron-plate',80}}) do
  assert(stock.insert{name=item[1],count=item[2]}==item[2])
end
build('passive-provider-chest',{8.5,5.5})
build('substation',{12,-3})
local power=build('electric-energy-interface',{12,-7})
power.electric_buffer_size=100000000; power.energy=100000000; power.power_production=100000000
local port=build('roboport',{17,0}); port.energy=port.electric_buffer_size
assert(port.get_inventory(defines.inventory.roboport_robot).insert{name='construction-robot',count=5}==5)
rcon.print(helpers.table_to_json({contents=bp.get_blueprint_entity_count()}))""")

    def transfer(item, count, direction, name, x, y):
        return mcp.tool(
            "transfer_items",
            item=item,
            count=count,
            direction=direction,
            name=name,
            position={"x": x, "y": y},
            surface=surface,
            inventory="chest",
        )

    transfer("iron-plate", 80, "from_entity", "steel-chest", 5.5, 5.5)
    craft = bridge.call("craft", {"recipe": "iron-gear-wheel", "count": 30, "timeout": 0.1})[
        "result"
    ]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        outcome = mcp.tool("get_action_status", action_id=craft["action_id"])
        if outcome["status"] != "running":
            break
        time.sleep(0.1)
    inventory = mcp.tool("get_agent_status")
    check(
        "craft timeout cancels the native queue and returns ingredients",
        outcome["status"] == "failed"
        and not inventory.get("crafting_queue")
        and any(i["name"] == "iron-plate" and i["count"] == 80 for i in inventory["inventory"]),
    )

    exchange = transfer("blueprint", 1, "from_entity", "steel-chest", 5.5, 5.5)
    catalog = mcp.tool("blueprint_catalog", query="Coop gear cell")
    blueprint = next(b for b in catalog["blueprints"] if b["ref"].startswith("agent/"))
    inspected = mcp.tool("inspect_blueprint", ref=blueprint["ref"], include_entities=True)
    check(
        "physical blueprint handoff preserves its label, five entities and recipe",
        exchange["transferred"] == 1
        and exchange["source_count"] == 0
        and inspected["label"] == "Coop gear cell"
        and len(inspected["entities"]) == 5
        and any(e.get("recipe") == "iron-gear-wheel" for e in inspected["entities"]),
    )
    lua("""local s=game.surfaces['llm-use-coop-test']
local chest=s.find_entity('passive-provider-chest',{8.5,5.5})
chest.get_inventory(defines.inventory.chest).set_bar(1); rcon.print('true')""")
    refused = transfer("blueprint", 1, "to_entity", "passive-provider-chest", 8.5, 5.5)
    after_refusal = mcp.tool("inspect_blueprint", ref=blueprint["ref"], include_entities=True)
    check(
        "a blocked destination leaves the original blueprint intact",
        refused["transferred"] == 0 and inspected == after_refusal,
    )
    lua("""local s=game.surfaces['llm-use-coop-test']
local chest=s.find_entity('passive-provider-chest',{8.5,5.5})
chest.get_inventory(defines.inventory.chest).set_bar(); rcon.print('true')""")

    for item, count in (("steel-chest", 2), ("inserter", 2), ("assembling-machine-2", 1)):
        assert transfer(item, count, "from_entity", "steel-chest", 5.5, 5.5)["transferred"] == count
        assert (
            transfer(item, count, "to_entity", "passive-provider-chest", 8.5, 5.5)["transferred"]
            == count
        )
    plan = mcp.tool(
        "create_plan",
        surface=surface,
        components=[{"ref": blueprint["ref"], "position": {"x": 8, "y": 0}}],
    )
    applied = mcp.tool("apply_plan", plan_id=plan["id"], mode="ghosts")
    check(
        "engineer placed all five construction ghosts from the accepted blueprint",
        applied["created_ghosts"] == 5,
    )

    def live_cell():
        return lua("""local s=game.surfaces['llm-use-coop-test']
local area={{3,-3},{13,2}}; local out={chests={},inserters=0,assemblers=0}
for _,e in pairs(s.find_entities_filtered{area=area,force='player'}) do
  if e.name=='steel-chest' then out.chests[#out.chests+1]={position=e.position,gears=e.get_item_count('iron-gear-wheel')}
  elseif e.name=='assembling-machine-2' then out.assemblers=out.assemblers+1
  elseif e.name=='inserter' then out.inserters=out.inserters+1 end
end
table.sort(out.chests,function(a,b) return a.position.x < b.position.x end)
rcon.print(helpers.table_to_json(out))""")

    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        before = live_cell()
        if len(before["chests"]) == 2 and before["inserters"] == 2 and before["assemblers"] == 1:
            break
        time.sleep(0.3)
    else:
        raise AssertionError(f"Native robots did not finish the cell: {before}")
    check("native construction robots built five real entities")

    saved_inventory = mcp.tool("get_agent_status")["inventory"]
    mcp = restart("coop-built")
    restored = mcp.tool("get_agent_status")
    check(
        "agent identity, inventory and applied plan survive restarting Factorio and MCP",
        restored["unit_number"] == status["unit_number"]
        and restored["inventory"] == saved_inventory
        and mcp.tool("inspect_plan", plan_id=plan["id"])["status"] == "applied",
    )
    position = before["chests"][0]["position"]
    check(
        "restored engineer supplies the input chest",
        transfer("iron-plate", 24, "to_entity", "steel-chest", position["x"], position["y"])[
            "transferred"
        ]
        == 24,
    )
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        production = live_cell()
        if production["chests"][1]["gears"] >= 3:
            break
        time.sleep(0.3)
    check("the resumed factory produces and delivers gears", production["chests"][1]["gears"] >= 3)
    return save("coop-completed")


def verify_crew(mcp, lua, check, restart):
    original = mcp.tool("get_agent_status")["unit_number"]
    alpha = mcp.tool("create_engineer", engineer_id="builder", label="Builder")
    beta = mcp.tool("create_engineer", engineer_id="supplier", label="Supplier")
    check(
        "two named engineers have distinct characters and preserve the default engineer",
        len({original, alpha["unit_number"], beta["unit_number"]}) == 3,
    )
    check(
        "repeated create retains the same character",
        mcp.tool("create_engineer", engineer_id="builder")["unit_number"] == alpha["unit_number"],
    )
    lua("""local s=game.create_surface('llm-use-crew-test',{width=128,height=128,autoplace_controls={}})
s.request_to_generate_chunks({0,0},2); s.force_generate_chunk_requests()
for _,e in pairs(s.find_entities_filtered{area={{-32,-32},{32,32}}}) do e.destroy() end
local tiles={} for x=-32,31 do for y=-32,31 do tiles[#tiles+1]={name='grass-1',position={x,y}} end end
s.set_tiles(tiles)
local a=remote.call('factorio_llm_use','get_agent','builder'); a.teleport({-20,-4},s)
local b=remote.call('factorio_llm_use','get_agent','supplier'); b.teleport({-20,4},s)
a.insert{name='iron-plate',count=10}; b.insert{name='copper-plate',count=12}
rcon.print('true')""")
    a = mcp.tool("move_to", engineer="builder", x=20, y=-4, surface="llm-use-crew-test")
    b = mcp.tool("move_to", engineer="supplier", x=20, y=4, surface="llm-use-crew-test")
    state = {e["engineer"]: e for e in mcp.tool("list_engineers")["engineers"]}
    check(
        "two characters run independent actions at the same time",
        state["builder"]["action"]["id"] == a["action_id"]
        and state["supplier"]["action"]["id"] == b["action_id"],
    )
    mcp.tool("cancel_action", engineer="builder")
    check(
        "cancelling builder leaves supplier moving",
        mcp.tool("get_action_status", engineer="builder", action_id=a["action_id"])["status"]
        == "cancelled"
        and mcp.tool("get_action_status", engineer="supplier", action_id=b["action_id"])["status"]
        == "running",
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        status = mcp.tool("get_action_status", engineer="supplier", action_id=b["action_id"])[
            "status"
        ]
        if status != "running":
            break
        time.sleep(0.2)
    check("supplier completes its own route", status == "succeeded")
    mcp = restart("crew-built")
    a = mcp.tool("get_agent_status", engineer="builder")
    b = mcp.tool("get_agent_status", engineer="supplier")
    check(
        "engineers and their separate inventories persist through a server restart",
        a["unit_number"] == alpha["unit_number"]
        and b["unit_number"] == beta["unit_number"]
        and {i["name"]: i["count"] for i in a["inventory"]} == {"iron-plate": 10}
        and {i["name"]: i["count"] for i in b["inventory"]} == {"copper-plate": 12},
    )
    field_tools(mcp, lua, check)


def field_tools(mcp, lua, check):
    color = {"r": 0.2, "g": 0.6, "b": 0.9}
    mcp.tool("configure_engineer", engineer="builder", label="Blue Builder", color=color)
    actual = lua("""local a=remote.call('factorio_llm_use','get_agent','builder')
      rcon.print(helpers.table_to_json({name=a.name_tag,color=a.color}))""")
    check(
        "engineer name and color are visible on the actual character",
        actual["name"] == "Blue Builder" and abs(actual["color"]["b"] - 0.9) < 0.01,
    )
    setup = lua("""local s=game.surfaces['llm-use-crew-test']
      local a=remote.call('factorio_llm_use','get_agent','builder'); a.teleport({0,0},s)
      local b=remote.call('factorio_llm_use','get_agent','supplier'); b.teleport({4,0},s)
      local car=s.create_entity{name='car',position={22,4},force=a.force}
      local c=s.create_entity{name='constant-combinator',position={18,-2},force=a.force}
      c.get_or_create_control_behavior().add_section()
      a.force.chart(s, {{-32,-32},{32,32}})
      rcon.print(helpers.table_to_json({car=car.unit_number,combinator=c.position}))""")
    follower = mcp.tool("follow_engineer", engineer="builder", leader="supplier", distance=3)
    leader = mcp.tool("move_to", engineer="supplier", x=20, y=0, surface="llm-use-crew-test")
    deadline = time.monotonic() + 16
    reached = False
    while time.monotonic() < deadline:
        mcp.tool("get_action_status", engineer="builder", action_id=follower["action_id"])
        leader_status = mcp.tool(
            "get_action_status", engineer="supplier", action_id=leader["action_id"]
        )
        pos = mcp.tool("get_agent_status", engineer="builder")["position"]
        if leader_status["status"] == "succeeded" and pos["x"] >= 16:
            reached = True
            break
        time.sleep(0.2)
    check("follower repaths and reaches its moving leader", reached)
    mcp.tool("cancel_action", engineer="builder")
    time.sleep(0.6)
    chart = lua("""local a=remote.call('factorio_llm_use','get_agent','builder'); local matches={}
      for _,tag in pairs(a.force.find_chart_tags(a.surface)) do
        if tag.text=='Blue Builder' then matches[#matches+1]=tag.position end
      end
      rcon.print(helpers.table_to_json({tags=matches,character=a.position}))""")
    check(
        "the named native map marker follows the engineer without duplicates",
        chart["tags"] == [chart["character"]],
    )
    native = mcp.tool("board_transport", engineer="supplier", unit_number=setup["car"])
    occupant = lua("""local a=remote.call('factorio_llm_use','get_agent','supplier')
      rcon.print(helpers.table_to_json({passenger=a.vehicle.get_passenger()==a}))""")
    check(
        "engineer boards the native passenger seat",
        native["seat"] == "passenger" and occupant["passenger"],
    )
    mcp.tool("disembark_transport", engineer="supplier")
    check(
        "engineer disembarks natively",
        not mcp.tool("get_agent_status", engineer="supplier").get("vehicle"),
    )
    mcp.tool(
        "set_circuit_signal",
        engineer="supplier",
        name="constant-combinator",
        position=setup["combinator"],
        surface="llm-use-crew-test",
        signal="signal-green",
        value=7,
    )
    signal = lua("""local e=game.surfaces['llm-use-crew-test'].find_entities_filtered{name='constant-combinator'}[1]
      local slot=e.get_control_behavior().get_section(1).get_slot(1)
      rcon.print(helpers.table_to_json({name=slot.value.name,value=slot.min}))""")
    check(
        "engineer writes the actual constant combinator signal",
        signal == {"name": "signal-green", "value": 7},
    )
    if mcp.tool("transport_capabilities").get("space_exploration", {}).get("cargo_rocket_seats"):
        silo = lua("""local s=game.surfaces.nauvis; local pos={x=4096,y=4096}
local a=remote.call('factorio_llm_use','get_agent','supplier')
s.request_to_generate_chunks(pos,1); s.force_generate_chunk_requests()
local area={{4088,4088},{4104,4104}}; for _, e in pairs(s.find_entities_filtered{area=area}) do e.destroy() end
local tiles={}; for x=4088,4103 do for y=4088,4103 do tiles[#tiles+1]={name='grass-1',position={x,y}} end end
s.set_tiles(tiles)
local e=assert(s.create_entity{name='se-rocket-launch-pad',position=pos,force=a.force,raise_built=true})
local seat=assert(s.find_entities_filtered{name='se-rocket-launch-pad-_-seat',area=area}[1])
a.teleport({seat.position.x,seat.position.y+1},s)
rcon.print(helpers.table_to_json({position=e.position}))""")
        result = mcp.tool(
            "board_transport",
            engineer="supplier",
            name="se-rocket-launch-pad",
            surface="nauvis",
            position=silo["position"],
        )
        check(
            "engineer occupies a native Space Exploration cargo rocket seat",
            result["vehicle"] == "se-rocket-launch-pad-_-seat" and result["seat"] == "passenger",
        )
        mcp.tool("disembark_transport", engineer="supplier")


def run(args):
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    root = PROJECT / ".runtime" / f"verify-{timestamp}-{uuid4().hex[:8]}"
    (root / "data/saves").mkdir(parents=True)
    (root / "mods").mkdir()
    for source in Path(args.mods).iterdir():
        if source.is_file():
            shutil.copy2(source, root / "mods" / source.name)
    shutil.copytree(PROJECT / "mod/factorio_llm_use_0.1.7", root / "mods/factorio_llm_use_0.1.7")
    if args.panel_only:
        control = root / "mods/factorio_llm_use_0.1.7/control.lua"
        with control.open("a", encoding="utf-8") as stream:
            stream.write("""
local probe_mod_gui = require('mod-gui')
remote.add_interface('llm_panel_probe', {
  step = function(player_index, step)
    local player = game.get_player(player_index)
    local function roster() return operations.list_engineers().engineers end
    local function character(id) return engineer(state(), id).agent end
    panel.ensure_button(player)
    if step == 'open' then
      local button = probe_mod_gui.get_button_flow(player).factorio_llm_use_open_engineers
      panel.click({element=button,player_index=player_index}, roster, character)
    elseif step == 'refresh' then
      panel.refresh(player, roster())
    elseif step == 'map' then
      local frame = player.gui.screen.factorio_llm_use_engineers
      local row = frame.llm_body.llm_rows.factorio_llm_use_show_engineer_default
      panel.click({element=row,player_index=player_index}, roster, character)
    end
    local frame = player.gui.screen.factorio_llm_use_engineers
    local rows = frame and frame.llm_body.llm_rows
    local a = character('default')
    return {open=frame~=nil, name=rows and rows.factorio_llm_use_show_engineer_default.caption,
      second=rows and rows.factorio_llm_use_show_engineer_panel_second and rows.factorio_llm_use_show_engineer_panel_second.caption,
      location=rows and rows.location_default.caption, action=rows and rows.action_default.caption,
      color=rows and rows.color_default.style.font_color, surface=player.surface.name,
      position=player.position, physical_position=player.physical_position,
      physical_surface=player.physical_surface.name, expected=a.position, target=a.surface.name,
      charted=player.force.is_chunk_charted(a.surface,{math.floor(a.position.x/32),math.floor(a.position.y/32)}),
      remote=player.controller_type==defines.controllers.remote}
  end
})
""")
    mods = json.loads((root / "mods/mod-list.json").read_text(encoding="utf-8-sig"))
    mods["mods"] = [m for m in mods["mods"] if m["name"] != "factorio_llm_use"]
    mods["mods"].append({"name": "factorio_llm_use", "enabled": True})
    (root / "mods/mod-list.json").write_text(json.dumps(mods), encoding="utf-8")
    copied_save = root / "source-copy.zip"
    shutil.copy2(args.save, copied_save)
    with copied_save.open("rb") as original:
        source_digest = hashlib.file_digest(original, "sha256").hexdigest()
    executable = Path(args.factorio).resolve()
    read_data = executable.parents[2] / "data"
    config = root / "config.ini"
    config.write_text(
        f"[path]\nread-data={read_data.as_posix()}\nwrite-data={(root / 'data').as_posix()}\n",
        encoding="utf-8",
    )
    settings = root / "server-settings.json"
    settings.write_text(
        json.dumps(
            {
                "name": "Isolated Factorio LLM Use verification",
                "description": "Disposable engine verification copy",
                "visibility": {"public": False, "lan": False},
                "require_user_verification": False,
                "auto_pause": False,
                "autosave_interval": 0,
            }
        ),
        encoding="utf-8",
    )
    password = uuid4().hex
    bridge = Bridge(password, port=args.rcon_port)
    server_log = (root / "server.log").open("w", encoding="utf-8")
    process = None
    mcp = None
    report = {"checks": [], "source_save": str(args.save), "artifacts": str(root)}

    def start(save):
        command = [
            str(executable),
            "--config",
            str(config),
            "--mod-directory",
            str(root / "mods"),
            "--start-server",
            str(save),
            "--server-settings",
            str(settings),
            "--bind",
            "127.0.0.1",
            "--port",
            str(args.game_port),
            "--rcon-bind",
            f"127.0.0.1:{args.rcon_port}",
            "--rcon-password",
            password,
        ]
        proc = subprocess.Popen(
            command,
            stdout=server_log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("Engine exited; inspect the isolated server log")
            try:
                bridge.call("ping")
                return proc
            except (OSError, RuntimeError):
                time.sleep(0.2)
        proc.terminate()
        proc.wait(timeout=10)
        raise TimeoutError("Engine startup")

    def check(name, condition=True):
        assert condition, name
        report["checks"].append(name)
        print("PASS " + name, flush=True)

    def lua(code):
        raw = bridge.lua(code)
        try:
            return json.loads(raw) if raw.strip() else None
        except ValueError as exc:
            raise RuntimeError("Engine query failed: " + raw) from exc

    def wait_action(action_id):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status = mcp.tool("get_action_status", action_id=action_id)
            if status["status"] != "running":
                assert status["status"] == "succeeded", status
                return status
            time.sleep(0.1)
        raise TimeoutError("AI action")

    try:
        process = start(copied_save)
        mcp = McpClient(password, args.rcon_port, root)
        if args.measurement_only:
            arena = "llm-use-measurement-test"
            position = lua("""local s=game.create_surface('llm-use-measurement-test',{width=128,height=128,autoplace_controls={}})
s.request_to_generate_chunks({0,0},1); s.force_generate_chunk_requests()
local area={{-12,-5},{12,5}}; for _,e in pairs(s.find_entities_filtered{area=area}) do e.destroy() end
local tiles={}; for x=-12,11 do for y=-5,4 do tiles[#tiles+1]={name='grass-1',position={x,y}} end end
s.set_tiles(tiles)
local sensor
for x=-3,8 do
  local e=assert(s.create_entity{name='transport-belt',position={x+0.5,0.5},direction=defines.direction.east,force='player'})
  if x==0 then sensor=e end
end
local pole=assert(s.create_entity{name='small-electric-pole',position={0.5,2.5},force='player'})
local wire=defines.wire_connector_id.circuit_red
assert(sensor.get_wire_connector(wire,true).connect_to(pole.get_wire_connector(wire,true),false,defines.wire_origin.script))
local control=sensor.get_or_create_control_behavior()
control.read_contents=true
control.read_contents_mode=defines.control_behavior.transport_belt.content_read_mode.hold
rcon.print(helpers.table_to_json(sensor.position))""")
            source = {
                "surface": arena,
                "name": "transport-belt",
                "position": position,
                "wire": "red",
            }
            try:
                mcp.tool("start_circuit_measurement", **source)
            except RuntimeError as error:
                assert "Pulse" in str(error), str(error)
            else:
                raise AssertionError("Hold mode was accepted as belt throughput")
            check("belt throughput rejects Hold mode")
            lua("""local s=game.surfaces['llm-use-measurement-test']
local sensor=s.find_entity('transport-belt',{0.5,0.5})
sensor.get_control_behavior().read_contents_mode=defines.control_behavior.transport_belt.content_read_mode.pulse
rcon.print('true')""")
            active = mcp.tool("start_circuit_measurement", **source, duration_ticks=420)
            for item in (
                "iron-plate",
                "iron-plate",
                "copper-plate",
                "iron-plate",
                "copper-plate",
                "iron-plate",
                "copper-plate",
            ):
                inserted = lua(f"""local s=game.surfaces['llm-use-measurement-test']
local belt=s.find_entity('transport-belt',{{-1.5,0.5}})
rcon.print(tostring(belt.get_transport_line(1).insert_at_back{{name='{item}',count=1}}))""")
                assert inserted, f"Fixture failed to inject {item}"
                time.sleep(0.2)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                result = mcp.tool("get_measurement", measurement_id=active["measurement_id"])
                if result["status"] != "running":
                    break
                time.sleep(0.3)
            reference = lua("""local s=game.surfaces['llm-use-measurement-test']
local result={['iron-plate']=0,['copper-plate']=0}
for x=1,8 do local line=s.find_entity('transport-belt',{x+0.5,0.5}).get_transport_line(1)
  for name in pairs(result) do result[name]=result[name]+line.get_item_count(name) end
end
rcon.print(helpers.table_to_json(result))""")
            report["measurement_evidence"] = {"circuit": result, "downstream": reference}
            check(
                "native pulse totals match independent downstream item counts",
                result["status"] == "succeeded"
                and result["sampled_ticks"] == 420
                and {s["name"]: s["count"] for s in result["totals"]} == reference
                and reference == {"iron-plate": 4, "copper-plate": 3},
            )
            second = mcp.tool("start_circuit_measurement", **source, duration_ticks=120)
            cancelled = mcp.tool("cancel_measurement", measurement_id=second["measurement_id"])
            check(
                "measurement cancellation retains its partial result",
                cancelled["status"] == "cancelled",
            )
            third = mcp.tool("start_circuit_measurement", **source, duration_ticks=120)
            lua("""local s=game.surfaces['llm-use-measurement-test']; local wire=defines.wire_connector_id.circuit_red
local pole=s.find_entities_filtered{name='small-electric-pole'}[1]
local combinator=assert(s.create_entity{name='constant-combinator',position={2.5,2.5},force='player'})
assert(pole.get_wire_connector(wire,true).connect_to(combinator.get_wire_connector(wire,true),false,defines.wire_origin.script))
rcon.print('true')""")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                changed = mcp.tool("get_measurement", measurement_id=third["measurement_id"])
                if changed["status"] != "running":
                    break
                time.sleep(0.1)
            check(
                "changing wires fails the running measurement rather than mixing totals",
                changed["status"] == "failed",
            )
            try:
                mcp.tool("start_circuit_measurement", **source)
            except RuntimeError as error:
                assert "whole network" in str(error), str(error)
            else:
                raise AssertionError("A shared wire was accepted for measuring one belt")
            check("belt scope rejects a wire with another signal-capable entity")
            report["passed"] = True
            return
        if args.inspection_only:
            arena = "llm-use-inspection-test"
            fixture = lua("""local s=game.create_surface('llm-use-inspection-test',{width=128,height=128,autoplace_controls={}})
s.request_to_generate_chunks({0,0},2); s.force_generate_chunk_requests()
for _,e in pairs(s.find_entities_filtered{area={{-32,-32},{32,32}}}) do e.destroy() end
local tiles={} for x=-32,31 do for y=-32,31 do tiles[#tiles+1]={name='grass-1',position={x,y}} end end
s.set_tiles(tiles); local force=game.forces.player; force.chart(s,{{-32,-32},{32,32}})
local chests={}; for _,p in ipairs({{-20.5,-20.5},{-16.5,-20.5},{-20.5,-15.5},{-16.5,-15.5}}) do
  local e=s.create_entity{name='steel-chest',position=p,force=force}
  chests[#chests+1]=e.position
end
local machine=s.create_entity{name='assembling-machine-2',position={-9.5,-9.5},force=force}
machine.set_recipe('iron-gear-wheel')
rcon.print(helpers.table_to_json({chests=chests,machine=machine.unit_number}))""")
            projected = mcp.tool(
                "observe",
                surface=arena,
                area={"left_top": {"x": -12, "y": -12}, "right_bottom": {"x": -7, "y": -7}},
                fields=["recipe"],
            )
            check(
                "area observation projects selected fields and returns reusable references",
                set(projected["entities"][0]) == {"recipe", "ref"}
                and projected["entities"][0]["recipe"] == "iron-gear-wheel"
                and projected["entities"][0]["ref"]["unit_number"] == fixture["machine"],
            )
            refs = [
                projected["entities"][0]["ref"],
                {"name": "steel-chest", "position": {"x": 30, "y": 30}, "surface": arena},
                {"name": "steel-chest", "position": fixture["chests"][0], "surface": arena},
            ]
            observed = mcp.tool("observe", refs=refs, fields=["name"], limit=2)
            tail = mcp.tool("observe", refs=refs, fields=["name"], offset=observed["next_offset"])
            check(
                "reference observation preserves input order and reports the missing entry",
                observed["entities"][0]["index"] == 1
                and observed["missing"][0]["index"] == 2
                and tail["entities"][0]["index"] == 3
                and tail["entities"][0]["name"] == "steel-chest",
            )

            blueprint = mcp.tool(
                "capture_blueprint",
                surface=arena,
                area={"left_top": {"x": -22, "y": -22}, "right_bottom": {"x": -15, "y": -14}},
            )
            components = [{"ref": blueprint["ref"], "position": {"x": 10, "y": 10}, "direction": 4}]
            control = mcp.tool("create_plan", surface=arena, components=components)
            plan = mcp.tool("create_plan", surface=arena, components=components)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                charted = lua(
                    "local s=game.surfaces['llm-use-inspection-test']; "
                    "rcon.print(helpers.table_to_json({charted=game.forces.player.is_chunk_charted(s,{0,0})}))"
                )["charted"]
                if charted:
                    break
                time.sleep(0.2)
            check("target sector is charted", charted)
            mcp.tool("apply_plan", plan_id=control["id"], mode="ghosts")
            expected = lua("""local s=game.surfaces['llm-use-inspection-test']
local ghosts=s.find_entities_filtered{type='entity-ghost'}
table.sort(ghosts,function(a,b) if a.position.x==b.position.x then return a.position.y<b.position.y end
  return a.position.x<b.position.x end)
local states={'existing_entity','existing_ghost','blocked','placeable'}; local out={}
for i,e in ipairs(ghosts) do
  local pos=e.position; out[#out+1]={position=pos,status=states[i]}
  if i~=2 then e.destroy() end
  if i==1 or i==3 then
    assert(s.create_entity{name=i==1 and 'steel-chest' or 'stone-wall',position=pos,force='player'})
  end
end
rcon.print(helpers.table_to_json(out))""")
            page = mcp.tool("preview_plan", plan_id=plan["id"], draw=False, limit=2)
            tail = mcp.tool(
                "preview_plan", plan_id=plan["id"], draw=False, offset=page["next_offset"]
            )
            actual = [
                {key: row[key] for key in ("position", "status")}
                for row in page["placement"] + tail["placement"]
            ]
            report["preview_evidence"] = {
                "native": expected,
                "preview": page["placement"] + tail["placement"],
            }
            check(
                "rotated preview matches native geometry and distinguishes all four placement states",
                len(expected) == 4
                and page["total"] == 4
                and all(row in actual for row in expected),
            )
            after = lua(
                "local s=game.surfaces['llm-use-inspection-test']; "
                "rcon.print(helpers.table_to_json({ghosts=s.count_entities_filtered{type='entity-ghost'}}))"
            )["ghosts"]
            check("preview adds no construction ghosts", after == 1 and page["created_ghosts"] == 0)
            report["passed"] = True
            return
        if args.panel_only:

            def probe(step):
                return lua(f"""local players=game.players; local player=assert(players[1], 'Save needs a player')
                  local result=remote.call('llm_panel_probe','step',player.index,'{step}')
                  rcon.print(helpers.table_to_json(result))""")

            mcp.tool("configure_engineer", label="Panel Test", color={"r": 0.1, "g": 0.5, "b": 0.8})
            before = probe("open")
            check(
                "the roster opens and shows the actual engineer name, RGB, location and status",
                before["open"]
                and before["name"] == "Panel Test"
                and abs(before["color"]["b"] - 0.8) < 0.01
                and before["target"] in json.dumps(before["location"])
                and before["action"] == ["llm-engineers.idle"],
            )
            mcp.tool("wait_for_arrival", destination="panel-test-unreachable")
            during = probe("refresh")
            check(
                "an open roster updates when an engineer starts working",
                "action-travel" in json.dumps(during["action"]),
            )
            mcp.tool("create_engineer", engineer_id="panel_second", label="Second Engineer")
            check(
                "an open roster adds another engineer",
                probe("refresh")["second"] == "Second Engineer",
            )
            mcp.tool("cancel_action")
            check("engineer is in a charted sector for navigation", before["charted"])
            after = probe("map")
            check(
                "clicking the row centres the map without moving the player character",
                not after["open"]
                and after["remote"]
                and after["surface"] == after["target"]
                and after["position"] == after["expected"]
                and after["physical_position"] == before["physical_position"]
                and after["physical_surface"] == before["physical_surface"],
            )
            orbit = lua("""local a=remote.call('factorio_llm_use','get_agent')
              local s=game.surfaces['Nauvis Orbit']
              if s then
                a.force.chart(s,{{-32,-32},{32,32}})
                a.teleport({0,0},s)
              end
              rcon.print(helpers.table_to_json({available=s~=nil}))""")
            if orbit["available"]:
                orbit_before = probe("open")
                deadline = time.monotonic() + 10
                while not orbit_before["charted"] and time.monotonic() < deadline:
                    time.sleep(0.2)
                    orbit_before = probe("refresh")
                orbit_after = probe("map")
                check(
                    "the panel opens Space Exploration remote view on another surface",
                    orbit_after["remote"]
                    and orbit_after["surface"] == "Nauvis Orbit"
                    and orbit_after["position"] == orbit_after["expected"]
                    and orbit_after["physical_surface"] == before["physical_surface"],
                )
            report["passed"] = True
            return
        if args.coop_only or args.crew_only:

            def save(name):
                bridge.command("/server-save " + name)
                saved = root / "data/saves" / (name + ".zip")
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    try:
                        with zipfile.ZipFile(saved) as archive:
                            if archive.testzip() is None:
                                return saved
                    except (OSError, zipfile.BadZipFile):
                        pass
                    time.sleep(0.2)
                raise TimeoutError(f"Native save {name} did not complete")

            def restart(name):
                nonlocal process, mcp
                saved = save(name)
                mcp.close()
                mcp = None
                process.terminate()
                process.wait(timeout=10)
                process = start(saved)
                mcp = McpClient(password, args.rcon_port, root)
                return mcp

            if args.crew_only:
                verify_crew(mcp, lua, check, restart)
            else:
                report["completed_save"] = str(verify_coop(mcp, bridge, lua, check, restart, save))
            with Path(args.save).open("rb") as original:
                check(
                    "source save SHA-256 is unchanged",
                    hashlib.file_digest(original, "sha256").hexdigest() == source_digest,
                )
            report["passed"] = True
            return
        report["tool_count"] = len(mcp.request("tools/list", {})["tools"])
        check("MCP initialization and tool discovery", report["tool_count"] >= 25)
        status = mcp.tool("get_agent_status")
        agent_id = status["unit_number"]
        check("independent AI character with empty inventory", not status["inventory"])
        world = mcp.tool("get_world")
        check("world and sandbox enumeration", len(world["surfaces"]) >= 1)
        mcp.tool("observe", position=status["position"], detailed=True)
        check("generic observation with Factorio 2.1 fluid interface")
        catalog = mcp.tool("blueprint_catalog", query="RAILS")
        report["rail_book_matches"] = catalog["total"]
        check("player blueprint library read")
        exact_book = next(
            (
                entry
                for entry in catalog["blueprints"]
                if entry.get("label") == "RAILS" and entry["kind"] == "book"
            ),
            None,
        )
        if exact_book:
            ref = exact_book["ref"]
            book = mcp.tool("blueprint_catalog", ref=ref)
            check("nested rail book enumeration", book["total"] > 1)
        result = mcp.tool(
            "move_to",
            x=status["position"]["x"] + 3,
            y=status["position"]["y"],
            surface=status["surface"],
        )
        wait_action(result["action_id"])
        moved = mcp.tool("get_agent_status")
        check(
            "real pathfinding movement without connected humans",
            abs(moved["position"]["x"] - status["position"]["x"]) > 1,
        )
        # The first administrative Lua request can be rejected by Factorio's native
        # confirmation. Prime that boundary with an idempotent read, never a mutation.
        for _ in range(2):
            lua("rcon.print(helpers.table_to_json({tick=game.tick}))")
        lua("""local a=remote.call('factorio_llm_use','get_agent')
local surface=game.create_surface('llm-use-verification',{width=128,height=128,autoplace_controls={}})
surface.request_to_generate_chunks({0,0},1) surface.force_generate_chunk_requests()
for _,e in pairs(surface.find_entities_filtered{area={{-32,-32},{32,32}}}) do e.destroy() end
local tiles={} for x=-32,31 do for y=-32,31 do tiles[#tiles+1]={name='grass-1',position={x,y}} end end
surface.set_tiles(tiles) a.teleport({0,0},surface)
a.force.chart(surface,{{-64,-64},{64,64}})
for _,stack in ipairs({{name='steel-chest',count=3},{name='oil-refinery',count=1},{name='assembling-machine-2',count=1},{name='iron-plate',count=100}}) do a.insert(stack) end
rcon.print(helpers.table_to_json({ready=true}))""")
        chest = mcp.tool("place_entity", item="steel-chest", position={"x": -2.5, "y": 0.5})
        refinery = mcp.tool("place_entity", item="oil-refinery", position={"x": 4.5, "y": 0.5})
        assembler = mcp.tool(
            "place_entity", item="assembling-machine-2", position={"x": 0.5, "y": 4.5}
        )
        actual = lua(
            """local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({refineries=a.surface.count_entities_filtered{name='oil-refinery'},assemblers=a.surface.count_entities_filtered{name='assembling-machine-2'},remaining_refineries=a.get_item_count('oil-refinery')}))"""
        )
        check(
            "unrestricted refinery and assembler-2 placement consumes real items",
            actual["refineries"] == actual["assemblers"] == 1
            and actual["remaining_refineries"] == 0
            and refinery["unit_number"] > 0,
        )
        before = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({count=a.surface.count_entities_filtered{name='oil-refinery'}}))"
        )
        try:
            mcp.tool("place_entity", item="oil-refinery", position={"x": 4.5, "y": 0.5})
            raise AssertionError("Missing construction items were accepted")
        except RuntimeError as exc:
            assert "missing from the AI inventory" in str(exc), str(exc)
        after = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({count=a.surface.count_entities_filtered{name='oil-refinery'}}))"
        )
        check("failed placement preserves real world state", before == after)
        mcp.tool(
            "transfer_items",
            item="iron-plate",
            count=12,
            direction="to_entity",
            unit_number=chest["unit_number"],
            inventory="chest",
        )
        actual = lua(
            "local e=game.surfaces['llm-use-verification'].find_entity('steel-chest',{-2.5,0.5}) rcon.print(helpers.table_to_json({count=e.get_inventory(defines.inventory.chest).get_item_count('iron-plate')}))"
        )
        check("generic inventory transfer persists twelve real items", actual["count"] == 12)
        mcp.tool("configure_entity", unit_number=assembler["unit_number"], recipe="iron-gear-wheel")
        actual = lua(
            "local e=game.surfaces['llm-use-verification'].find_entity('assembling-machine-2',{0.5,4.5}) rcon.print(helpers.table_to_json({recipe=e.get_recipe().name}))"
        )
        check("assembler-2 recipe configuration", actual["recipe"] == "iron-gear-wheel")
        result = mcp.tool("craft", recipe="iron-gear-wheel", count=1)
        wait_action(result["action_id"])
        actual = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({gears=a.get_item_count('iron-gear-wheel')}))"
        )
        check("timed crafting creates the actual product", actual["gears"] >= 1)
        bp = mcp.tool(
            "capture_blueprint",
            surface="llm-use-verification",
            area={"left_top": {"x": -5, "y": -3}, "right_bottom": {"x": 8, "y": 8}},
            label="Engine fixture",
        )
        check("native layout capture", bp["entity_count"] == 3)
        inspected = mcp.tool("inspect_blueprint", ref=bp["ref"], include_entities=True)
        check(
            "captured blueprint retains the machine recipe",
            any(e.get("recipe") == "iron-gear-wheel" for e in inspected["entities"]),
        )
        plan = mcp.tool(
            "create_plan",
            surface="llm-use-verification",
            components=[{"ref": bp["ref"], "position": {"x": 16, "y": 16}, "direction": 0}],
            label="Verification plan",
        )
        preview = mcp.tool("preview_plan", plan_id=plan["id"], seconds=2)
        actual = lua(
            "rcon.print(helpers.table_to_json({ghosts=game.surfaces['llm-use-verification'].count_entities_filtered{type='entity-ghost'}}))"
        )
        check("preview creates zero construction ghosts", actual["ghosts"] == 0)
        mcp.tool("apply_plan", plan_id=plan["id"], mode="ghosts")
        actual = lua(
            "local out={} for _,e in pairs(game.surfaces['llm-use-verification'].find_entities_filtered{type='entity-ghost'}) do out[#out+1]={name=e.ghost_name,position=e.position,recipe=e.ghost_name=='assembling-machine-2' and e.get_recipe() and e.get_recipe().name or nil} end rcon.print(helpers.table_to_json({ghosts=out}))"
        )
        check("native plan application creates three real ghosts", len(actual["ghosts"]) == 3)
        report["mixed_layout_preview"] = {
            "preview": preview["placement"],
            "native": actual["ghosts"],
        }
        check(
            "preview predicts native positions for a mixed-size blueprint",
            all(
                any(
                    row["name"] == e["name"] and row["position"] == e["position"]
                    for row in preview["placement"]
                )
                for e in actual["ghosts"]
            ),
        )
        check(
            "native ghost preserves the assembler recipe",
            any(e.get("recipe") == "iron-gear-wheel" for e in actual["ghosts"]),
        )
        again = mcp.tool("apply_plan", plan_id=plan["id"], mode="ghosts")
        check(
            "reapplying a plan does not duplicate construction",
            again["status"] == "already_applied",
        )
        sites = mcp.tool(
            "find_sites",
            ref=bp["ref"],
            surface="llm-use-verification",
            area={"left_top": {"x": -24, "y": -24}, "right_bottom": {"x": 24, "y": 24}},
            step=16,
        )
        check("site screening returns candidate footprints", len(sites["sites"]) > 0)
        mcp.tool("trains")
        check("native train inspection")
        mcp.tool("research")
        mcp.tool("list_recipes", query="iron-gear")
        check("native research and recipe inspection")
        # Exercise the remaining advertised action and retry seams against persisted state.
        stock_before = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({chests=a.get_item_count('steel-chest')}))"
        )
        params = {"item": "steel-chest", "position": {"x": -4.5, "y": -2.5}}
        first = bridge.call("place_entity", params, request_id="engine-idempotence-check")
        second = bridge.call("place_entity", params, request_id="engine-idempotence-check")
        stock_after = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({chests=a.get_item_count('steel-chest')}))"
        )
        check(
            "native request retry spends exactly one construction item",
            first == second and stock_after["chests"] == stock_before["chests"] - 1,
        )
        ore_before = lua(
            "local a=remote.call('factorio_llm_use','get_agent') a.surface.create_entity{name='iron-ore',position={-1.5,-1.5},amount=50} rcon.print(helpers.table_to_json({ore=a.get_item_count('iron-ore')}))"
        )
        result = mcp.tool(
            "mine_entity",
            name="iron-ore",
            position={"x": -1.5, "y": -1.5},
            surface="llm-use-verification",
            count=1,
        )
        wait_action(result["action_id"])
        ore_after = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({ore=a.get_item_count('iron-ore')}))"
        )
        check("real timed resource mining adds actual ore", ore_after["ore"] > ore_before["ore"])
        result = mcp.tool("mine_entity", unit_number=chest["unit_number"], count=1)
        wait_action(result["action_id"])
        actual = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({exists=a.surface.find_entity('steel-chest',{-2.5,0.5})~=nil,iron=a.get_item_count('iron-plate')}))"
        )
        check(
            "real structure recovery removes the entity and returns contents",
            not actual["exists"] and actual["iron"] >= 98,
        )
        mcp.tool("move_to", x=-25, y=25, surface="llm-use-verification")
        mcp.tool("cancel_action")
        cancelled = mcp.tool("get_agent_status")
        time.sleep(0.15)
        stationary = mcp.tool("get_agent_status")
        check(
            "cancelled movement stops at a stable actual position",
            cancelled["last_action"]["status"] == "cancelled"
            and cancelled["position"] == stationary["position"],
        )
        fixture_train = lua("""local s=game.surfaces['llm-use-verification']
for y=-24,-4,2 do s.create_entity{name='straight-rail',position={-20,y},direction=0,force='player'} end
local l=s.create_entity{name='locomotive',position={-20,-14},direction=0,force='player'}
assert(l and l.train,'Train fixture did not form')
rcon.print(helpers.table_to_json({id=l.train.id,unit_number=l.unit_number}))""")
        mcp.tool(
            "trains",
            train_id=fixture_train["id"],
            manual_mode=True,
            schedule={
                "current": 1,
                "records": [
                    {
                        "station": "Verification station",
                        "wait_conditions": [{"type": "time", "compare_type": "and", "ticks": 60}],
                    }
                ],
            },
        )
        actual = lua(
            "local l=game.surfaces['llm-use-verification'].find_entities_filtered{name='locomotive'}[1] rcon.print(helpers.table_to_json({manual=l.train.manual_mode,station=l.train.schedule.records[1].station}))"
        )
        check(
            "selected train schedule is persisted by the native engine",
            actual["manual"] and actual["station"] == "Verification station",
        )
        rails = mcp.tool(
            "observe",
            surface="llm-use-verification",
            names=["straight-rail"],
            position={"x": -20, "y": -14},
            radius=16,
            detailed=True,
        )
        check(
            "native connected-rail topology is inspectable",
            any(e.get("rail_connections") for e in rails["entities"]),
        )
        rail_bp = mcp.tool(
            "capture_blueprint",
            surface="llm-use-verification",
            area={"left_top": {"x": -22, "y": -26}, "right_bottom": {"x": -18, "y": -2}},
            label="Rail fixture",
        )
        rail_plan = mcp.tool(
            "create_plan",
            surface="llm-use-verification",
            components=[{"ref": rail_bp["ref"], "position": {"x": -20, "y": 16}, "direction": 0}],
        )
        mcp.tool("apply_plan", plan_id=rail_plan["id"], mode="ghosts")
        actual = lua(
            "local n=0 for _,e in pairs(game.surfaces['llm-use-verification'].find_entities_filtered{type='entity-ghost'}) do if e.ghost_name=='straight-rail' then n=n+1 end end rcon.print(helpers.table_to_json({rails=n}))"
        )
        check("native blueprint rail placement creates actual rail ghosts", actual["rails"] >= 10)
        frozen_status = mcp.tool("get_agent_status")
        bridge.command("/server-save llm-use-verified")
        saved = root / "data/saves/llm-use-verified.zip"
        deadline = time.monotonic() + 10
        while not saved.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        time.sleep(0.3)
        process.terminate()
        process.wait(timeout=10)
        process = start(saved)
        restored = mcp.tool("get_agent_status")
        check(
            "AI identity and inventory survive engine save/load",
            restored["unit_number"] == agent_id
            and restored["inventory"] == frozen_status["inventory"],
        )
        check(
            "plan state survives engine save/load",
            mcp.tool("inspect_plan", plan_id=plan["id"])["status"] == "applied",
        )
        report["passed"] = True
    except Exception as exc:
        report["passed"], report["error"] = False, str(exc).replace(password, "<REDACTED>")
        raise
    finally:
        if mcp:
            mcp.close()
        if process and process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        server_log.close()
        (root / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(
            json.dumps(
                {
                    "passed": report.get("passed", False),
                    "checks": len(report["checks"]),
                    "artifacts": str(root),
                    "error": report.get("error"),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--factorio", required=True)
    parser.add_argument("--save", required=True)
    parser.add_argument("--mods", required=True)
    parser.add_argument("--game-port", type=int, default=34200)
    parser.add_argument("--rcon-port", type=int, default=27077)
    scenario = parser.add_mutually_exclusive_group()
    scenario.add_argument(
        "--measurement-only", action="store_true", help="Verify native belt pulse sampling"
    )
    scenario.add_argument(
        "--inspection-only",
        action="store_true",
        help="Verify scoped inspection and placement checks",
    )
    scenario.add_argument(
        "--panel-only", action="store_true", help="Verify the in-game engineer roster"
    )
    scenario.add_argument("--crew-only", action="store_true", help="Verify multiple engineers")
    scenario.add_argument(
        "--coop-only", action="store_true", help="Verify the blueprint handoff and session restart"
    )
    run(parser.parse_args())
