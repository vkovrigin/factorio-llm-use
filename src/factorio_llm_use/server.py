"""MCP entry point. Game mechanics and persistent state live in the companion mod."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .bridge import Bridge, BridgeError


def create_server(bridge: Bridge, default_engineer: str | None = None) -> MCPServer:
    server = MCPServer("Factorio LLM Use")

    async def invoke(operation: str, params: dict[str, Any] | None = None) -> str:
        if default_engineer and operation not in {"list_engineers", "create_engineer"}:
            params = dict(params or {})
            params["engineer"] = params.get("engineer") or default_engineer
        try:
            result = await asyncio.to_thread(bridge.call, operation, params)
        except (BridgeError, OSError) as exc:
            raise ToolError(str(exc)) from exc
        return json.dumps(result, ensure_ascii=False)

    @server.tool()
    async def list_engineers() -> str:
        """List engineer IDs, names, character positions and active actions in this game."""
        return await invoke("list_engineers")

    @server.tool()
    async def create_engineer(engineer_id: str, label: str | None = None) -> str:
        """Create an independent engineer near player spawn or return one with this ID.

        Pass its ID as engineer to action, inventory and construction tools. For long
        actions, poll get_action_status for that same engineer to keep its action alive.
        """
        return await invoke("create_engineer", locals_to_params(locals()))

    @server.tool()
    async def factorio_ping(engineer: str | None = None) -> str:
        """Check the connection, game version and supported operations."""
        return await invoke("ping", locals_to_params(locals()))

    @server.tool()
    async def get_world() -> str:
        """List surfaces, sandbox surfaces, players, forces and simulation state."""
        return await invoke("world")

    @server.tool()
    async def get_agent_status(engineer: str | None = None) -> str:
        """Read the independent AI character's actual inventory, position and action."""
        return await invoke("agent_status", locals_to_params(locals()))

    @server.tool()
    async def configure_engineer(
        label: str | None = None, color: dict[str, float] | None = None, engineer: str | None = None
    ) -> str:
        """Set an engineer's visible name and RGB color (channels 0–1), including after respawn."""
        return await invoke("configure_engineer", locals_to_params(locals()))

    @server.tool()
    async def respawn_agent(engineer: str | None = None) -> str:
        """Recover a dead or missing AI at the player force spawn with an empty inventory.

        Leaves corpses and their items untouched. An already living AI is unchanged.
        Death also triggers automatic recovery after 300 game ticks.
        """
        return await invoke("respawn_agent", locals_to_params(locals()))

    @server.tool()
    async def observe(
        surface: str = "nauvis",
        area: dict[str, Any] | None = None,
        position: dict[str, float] | None = None,
        radius: float | None = None,
        names: list[str] | None = None,
        types: list[str] | None = None,
        detailed: bool = False,
        offset: int = 0,
        limit: int = 100,
        engineer: str | None = None,
        refs: list[dict[str, Any]] | None = None,
        fields: list[str] | None = None,
    ) -> str:
        """Read entities in an area or by reference. Results include the game tick.

        Use area {left_top:{x,y},right_bottom:{x,y}}, position/radius (default radius 32),
        or refs [{unit_number,surface?} | {name,position:{x,y},surface?}]. Missing references
        are reported separately by input index. Pass fields to return only those applicable
        fields plus entity references. Fields include name, type, position, direction,
        unit_number, surface, force, quality, status, ghost_name, amount, station_name,
        health, recipe, fluids, electric_network_id, energy, inventories and rail_connections.
        Without fields, detailed=true includes all supported details.
        """
        return await invoke("observe", locals_to_params(locals()))

    @server.tool()
    async def inspect_entity(
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str = "nauvis",
        engineer: str | None = None,
    ) -> str:
        """Inspect an entity, including inventory indices and connected rails. No reach required."""
        return await invoke("inspect_entity", locals_to_params(locals()))

    @server.tool()
    async def move_to(
        x: float,
        y: float,
        surface: str | None = None,
        within: float = 0.5,
        timeout: float = 120,
        engineer: str | None = None,
    ) -> str:
        """Walk with the engine pathfinder. Returns an action ID; never teleports."""
        return await invoke("move_to", locals_to_params(locals()))

    @server.tool()
    async def follow_player(
        player: str, distance: float = 3, timeout: float = 300, engineer: str | None = None
    ) -> str:
        """Follow a connected player on foot, repath when they move, and wait across surfaces."""
        return await invoke("follow_player", locals_to_params(locals()))

    @server.tool()
    async def follow_engineer(
        leader: str, distance: float = 3, timeout: float = 300, engineer: str | None = None
    ) -> str:
        """Follow another engineer on foot until cancelled, timed out, or the leader dies."""
        return await invoke("follow_engineer", locals_to_params(locals()))

    @server.tool()
    async def board_transport(
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        seat: Literal["driver", "passenger"] | None = None,
        engineer: str | None = None,
    ) -> str:
        """Board a nearby friendly vehicle or a Space Exploration cargo rocket silo seat."""
        return await invoke("board_transport", locals_to_params(locals()))

    @server.tool()
    async def disembark_transport(engineer: str | None = None) -> str:
        """Leave the engineer's seat using native vehicle rules."""
        return await invoke("disembark_transport", locals_to_params(locals()))

    @server.tool()
    async def wait_for_arrival(
        destination: str, timeout: float = 600, engineer: str | None = None
    ) -> str:
        """Start tracking arrival at a named surface during a native ride or flight."""
        return await invoke("wait_for_arrival", locals_to_params(locals()))

    @server.tool()
    async def set_circuit_signal(
        signal: str,
        value: int,
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        section: int = 1,
        slot: int = 1,
        engineer: str | None = None,
    ) -> str:
        """Write one virtual signal to an authorized nearby constant combinator slot."""
        return await invoke("set_circuit_signal", locals_to_params(locals()))

    @server.tool()
    async def start_circuit_measurement(
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        wire: Literal["red", "green"] = "red",
        duration_ticks: int = 600,
        scope: Literal["belt", "network"] = "belt",
        engineer: str | None = None,
    ) -> str:
        """Sample native circuit signals for a bounded number of game ticks.

        With scope=belt, use a belt in Pulse read mode on a dedicated wire connected
        only to that belt and poles. With scope=network, sums describe all senders on
        the wire. Sustained values are summed each tick and are not item throughput.
        No circuit or belt configuration is changed. Poll get_measurement for results.
        """
        return await invoke("start_circuit_measurement", locals_to_params(locals()))

    @server.tool()
    async def get_measurement(measurement_id: str, engineer: str | None = None) -> str:
        """Read the measurement status, sampled ticks, totals and counts per game minute."""
        return await invoke("get_measurement", locals_to_params(locals()))

    @server.tool()
    async def cancel_measurement(measurement_id: str, engineer: str | None = None) -> str:
        """Stop sampling and retain the partial result."""
        return await invoke("cancel_measurement", locals_to_params(locals()))

    @server.tool()
    async def transport_capabilities() -> str:
        """List available transport operations and Space Exploration launch signals."""
        return await invoke("transport_capabilities")

    @server.tool()
    async def mine_entity(
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        count: int = 1,
        timeout: float = 120,
        engineer: str | None = None,
    ) -> str:
        """Mine resources or recover structures using real mining time and interaction reach."""
        return await invoke("mine_entity", locals_to_params(locals()))

    @server.tool()
    async def craft(
        recipe: str, count: int = 1, quality: str | None = None, engineer: str | None = None
    ) -> str:
        """Queue hand crafting using real ingredients and game time. Returns an action ID."""
        return await invoke("craft", locals_to_params(locals()))

    @server.tool()
    async def get_action_status(action_id: str | None = None, engineer: str | None = None) -> str:
        """Read completion, cancellation or failure of the current or most recent action."""
        return await invoke("action_status", locals_to_params(locals()))

    @server.tool()
    async def cancel_action(engineer: str | None = None) -> str:
        """Stop the AI character and cancel its current action, returning crafting ingredients."""
        return await invoke("cancel_action", locals_to_params(locals()))

    @server.tool()
    async def place_entity(
        item: str,
        position: dict[str, float],
        direction: int = 0,
        quality: str = "normal",
        underground_type: Literal["input", "output"] | None = None,
        engineer: str | None = None,
    ) -> str:
        """Build any item.place_result prototype from the AI inventory within normal reach.

        There is no entity whitelist. The engine checks collisions and placement rules.
        For complete layouts, tiles, wires and settings, use native blueprint plans.
        """
        return await invoke("place_entity", locals_to_params(locals()))

    @server.tool()
    async def transfer_items(
        item: str,
        count: int,
        direction: Literal["to_entity", "from_entity"],
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        inventory: str | int | None = None,
        quality: str = "normal",
        engineer: str | None = None,
    ) -> str:
        """Transfer real items to/from a nearby entity.

        Discover inventory indices with inspect_entity. inventory accepts a numeric index
        or a defines.inventory name. No per-entity role whitelist.
        """
        return await invoke("transfer_items", locals_to_params(locals()))

    @server.tool()
    async def configure_entity(
        unit_number: int | None = None,
        name: str | None = None,
        position: dict[str, float] | None = None,
        surface: str | None = None,
        recipe: str | None = None,
        rotate: bool = False,
        direction: int | None = None,
        station_name: str | None = None,
        control_parameters: dict[str, Any] | None = None,
        engineer: str | None = None,
    ) -> str:
        """Configure a nearby machine, station or control behavior using native entity methods."""
        return await invoke("configure_entity", locals_to_params(locals()))

    @server.tool()
    async def list_prototypes(
        kind: Literal["entity", "item", "recipe", "technology", "tile"] = "entity",
        query: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> str:
        """Discover installed base, expansion and mod prototypes by name."""
        return await invoke("prototypes", locals_to_params(locals()))

    @server.tool()
    async def list_recipes(
        query: str | None = None, include_locked: bool = False, offset: int = 0, limit: int = 50
    ) -> str:
        """Read real recipe ingredients, products, category, energy and research availability."""
        return await invoke("recipes", locals_to_params(locals()))

    @server.tool()
    async def research(start: str | None = None, force: str = "player") -> str:
        """Read research and available technologies; optionally queue a technology normally."""
        return await invoke("research", locals_to_params(locals()))

    @server.tool()
    async def trains(
        train_id: int | None = None,
        surface: str | None = None,
        manual_mode: bool | None = None,
        schedule: dict[str, Any] | None = None,
        go_to_station: int | None = None,
    ) -> str:
        """Inspect trains, schedules and carriages; modify one explicit train ID when requested.

        schedule uses Factorio's TrainSchedule structure. Groups and interrupts are available
        through get_schedule() in the advanced Lua tool; a basic schedule is a separate interface.
        """
        return await invoke("trains", locals_to_params(locals()))

    @server.tool()
    async def blueprint_catalog(
        ref: str | None = None,
        query: str | None = None,
        recursive: bool = False,
        offset: int = 0,
        limit: int = 100,
        engineer: str | None = None,
    ) -> str:
        """Browse player/game libraries, nested books, inventory and captured blueprints.

        Returned references identify exact records. Search RAILS or a project label with query.
        Original library records are never modified.
        """
        return await invoke("blueprint_catalog", locals_to_params(locals()))

    @server.tool()
    async def capture_blueprint(
        surface: str,
        area: dict[str, Any],
        label: str = "Captured layout",
        include_tiles: bool = False,
        include_trains: bool = False,
        engineer: str | None = None,
    ) -> str:
        """Capture a layout, including sandbox surfaces, with native blueprint settings."""
        return await invoke("blueprint_capture", locals_to_params(locals()))

    @server.tool()
    async def import_blueprint(data: str, engineer: str | None = None) -> str:
        """Import an exported blueprint or nested book into bridge-owned storage."""
        return await invoke("blueprint_import", locals_to_params(locals()))

    @server.tool()
    async def export_blueprint(ref: str, engineer: str | None = None) -> str:
        """Export an exact blueprint or book record as a standard Factorio string."""
        return await invoke("blueprint_export", locals_to_params(locals()))

    @server.tool()
    async def inspect_blueprint(
        ref: str, include_entities: bool = False, engineer: str | None = None
    ) -> str:
        """Read footprint, quantities, stations, grid snapping and optional full native entities."""
        return await invoke("blueprint_inspect", locals_to_params(locals()))

    @server.tool()
    async def find_sites(
        ref: str,
        surface: str,
        area: dict[str, Any],
        direction: int = 0,
        step: int = 32,
        allow_resources: bool = False,
        offset: int = 0,
        limit: int = 200,
        engineer: str | None = None,
    ) -> str:
        """Find candidate footprints without existing structures, water or cliffs.

        This is terrain screening. Plan rail approaches, grid alignment, utilities and future
        expansion separately from the returned footprints, using the user's blueprint standards.
        """
        return await invoke("find_sites", locals_to_params(locals()))

    @server.tool()
    async def create_plan(
        surface: str,
        components: list[dict[str, Any]],
        label: str = "Construction plan",
        engineer: str | None = None,
    ) -> str:
        """Freeze an ordered plan of native blueprints without building anything.

        Each component is {ref,position:{x,y},direction:0|4|8|12,label?}.
        Include factory blocks, stations, signals and rail book segments in one plan.
        """
        return await invoke("plan_create", locals_to_params(locals()))

    @server.tool()
    async def inspect_plan(plan_id: str, engineer: str | None = None) -> str:
        """Read a persistent construction plan and its application state."""
        return await invoke("plan_inspect", locals_to_params(locals()))

    @server.tool()
    async def preview_plan(
        plan_id: str,
        seconds: int = 60,
        engineer: str | None = None,
        draw: bool = True,
        offset: int = 0,
        limit: int = 100,
    ) -> str:
        """Check planned entity positions and optionally draw footprint overlays.

        Returns a page of placeable, existing entity, existing ghost, blocked, or
        unverified entries. Existing matches are geometric. Grid snapping, tile work,
        and interactions between planned entities require separate verification.
        """
        return await invoke("plan_preview", locals_to_params(locals()))

    @server.tool()
    async def apply_plan(plan_id: str, mode: Literal["ghosts"], engineer: str | None = None) -> str:
        """Place a plan as native ghosts. Supplied construction robots can build them immediately.

        Use only when the assigned task authorizes placing ghosts. Normal placement does not
        force deconstruction. Real construction uses the existing factory's normal materials.
        """
        return await invoke("plan_apply", locals_to_params(locals()))

    @server.tool()
    async def shoot_at(
        position: dict[str, float], seconds: float = 2, engineer: str | None = None
    ) -> str:
        """Aim/shoot for a bounded duration with real weapons/ammo; executed per tick by the mod.

        This primitive does not establish reliable autonomous combat or tactical threat response.
        """
        return await invoke("shoot_at", locals_to_params(locals()))

    @server.tool()
    async def execute_lua(code: str) -> str:
        """Run explicit administrative Lua for advanced game/mod capabilities not covered above.

        Use rcon.print(helpers.table_to_json(...)) to return data. Obtain the independent character
        through remote.call('factorio_llm_use','get_agent'). This has full game scripting power:
        use the specific tools for ordinary gameplay and respect the user's task scope.
        """
        return await asyncio.to_thread(bridge.lua, code)

    return server


def locals_to_params(values: dict[str, Any]) -> dict[str, Any]:
    return {
        name: value
        for name, value in values.items()
        if name not in {"invoke", "server"} and not (name == "engineer" and value is None)
    }


def main() -> None:
    password = os.environ.get("FACTORIO_RCON_PASSWORD", "")
    password_file = os.environ.get("FACTORIO_RCON_PASSWORD_FILE")
    if not password and password_file:
        password = Path(password_file).read_text(encoding="utf-8-sig").strip()
    bridge = Bridge(
        password,
        os.environ.get("FACTORIO_RCON_HOST", "127.0.0.1"),
        int(os.environ.get("FACTORIO_RCON_PORT", "27075")),
    )
    stop = threading.Event()
    default_engineer = os.environ.get("FACTORIO_ENGINEER_ID")

    def heartbeat() -> None:
        while not stop.wait(2):
            try:
                bridge.call("ping", {"engineer": default_engineer} if default_engineer else None)
            except (OSError, RuntimeError):
                pass

    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        create_server(bridge, default_engineer).run()
    finally:
        stop.set()


if __name__ == "__main__":
    main()
