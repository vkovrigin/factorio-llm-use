# Architecture

`MCP client -> Python stdio server -> Source RCON -> persistent mod -> Factorio engine`

The mod is the owner of the AI character, actions, path requests, blueprint copies,
plans and recent request results. Its event handlers are registered from source
whenever Factorio loads the mod. Save/load and multiplayer clients therefore load
the same event set; handlers are not injected transiently through console commands.

## Modules

- `bridge.py`: serialized RCON authentication/framing, protocol matching and retry IDs.
- `server.py`: discoverable MCP tool schemas and controller heartbeat.
- `control.lua`: request dispatch, result caching and stable event registration.
- `agent.lua`: the independent character and ordinary timed game actions.
- `world.lua`: prototype-driven observation, inventory discovery, recipes and trains.
- `blueprints.lua`: exact library references, native capture/import/export, plans and previews.

The normal game interface uses `/llm-use` commands and does not need arbitrary Lua
for basic operation. The advanced Lua tool is a separate administrative capability.
It can access the AI with `remote.call('factorio_llm_use', 'get_agent')`, use other
mods' remote interfaces, or inspect native game features that do not yet have a
dedicated typed tool. The assistant remains responsible for the assigned task scope.

## Identity and execution

Each engineer is a persistent `LuaEntity` character. Each has its own inventory,
blueprints, construction plans and active action. Engineers can work independently
in the same game and share the player force's factories and research.

Use `list_engineers` to see the roster and `create_engineer(engineer_id, label)` to
add a named character. Pass `engineer` to the action and construction tools to
address a character. A dedicated MCP process can set `FACTORIO_ENGINEER_ID` for its
default target. When explicitly targeting another engineer, poll that engineer's
running action to keep its heartbeat current.

`configure_engineer` changes the visible name and RGB color. The mod updates one
native chart tag per engineer on charted terrain, so players on their force can
find them on the map. The tag follows the character, moves between surfaces and
is recreated after respawn. Factorio controls chart-tag display on the client.

`follow_player` and `follow_engineer` use native walking and refresh the route as
the leader moves. A follower waits when the leader changes surface and stops when
the leader disappears, the action is cancelled, or its timer ends.

## Transport

- `board_transport` and `disembark_transport` use native seats on vehicles and
  rolling stock. Space Exploration cargo silos resolve to an existing reachable
  rocket passenger seat. On an SE spaceship, walk onto its deck before flight.
- `wait_for_arrival` observes the real character's surface and finishes when it
  reaches the named destination. It waits until the end of a cargo rocket's
  spectator-seat phase.
- `set_circuit_signal` writes one virtual signal to a reachable combinator, in an
  unnamed section. For SE, a configured rocket silo can launch on `signal-green`.
  A configured spaceship console accepts `se-spaceship-launch`. SE owns routing,
  fuel, integrity checks, landing and scheduling. Configure the route through the
  native SE interface or schedule before issuing a launch signal.
Movement and shooting are applied by game ticks, while the MCP client polls action
state. A missing heartbeat cancels movement and mining, and returns unconsumed
crafting ingredients. Combat tactics and reliable automatic retreat are not claimed.

The original engineer retains the ID `default` and lives in `storage.llm.agent`.
Additional engineers persist under `storage.llm.engineers`. `on_entity_died` clears
that reference, fails the active action and stores a deadline 300 ticks ahead.
The persistent tick handler creates an empty character at the player force spawn
on Nauvis (or the first surface if Nauvis is absent), replacing the shared reference.
It never edits the dead character's loot or corpse. A missing/invalid character in
an old save also starts recovery, and blocked spawns retry after 60 ticks. Pending
deadlines survive save/load. `respawn_agent` permits immediate manual recovery and
is a no-op when the character is already alive. Tools resolve the shared reference
at call time; path results for interrupted actions cannot resume on the new AI.

Retries retain the same request ID. The mod stores the most recent 512 responses
in save state, so a lost response can be retried without repeating an operation
within that retention window. Results outside the window are not an exactly-once
guarantee. Long-running actions return IDs instead of holding the RCON call open.

## Blueprints and construction

Library references use `game/<index>`, `player/<player-index>/<record-index>` and
nested `/child-index` suffixes. The engineer's inventory uses `agent/<slot>`.
Captures and imports use `stored/<slot>`. Plans freeze
independent copies of each source blueprint, preserving user library records.

Footprint/site tools provide geometry and terrain screening, not a guarantee that
a complete rail network is operable. The assistant must reason about rail approaches,
signals, train length, station roles, throughput, water, power and future expansion.
Rail connections and train schedules are observable through the native engine.

Application uses native `build_blueprint` with normal placement. It does not use
forced or superforced demolition. A component that places no ghosts is reported as
an error; the caller must distinguish blocked placement from already existing work.
On component failure, newly returned ghosts from earlier components are removed
where they remain ghosts. Events in other mods can change entities during placement,
so this is not a transaction over arbitrary third-party script effects.

An overlay preview creates no construction ghosts. Ghost application is explicitly
requested and can trigger normal robot construction. Ordinary individual placement
consumes real inventory items and discovers any installed item placement prototype.

`observe` reads an area or a list of entity references. A `fields` list requests
only the necessary fields and includes a reusable reference in each row. Reference
lookups report missing entries by input index. The result includes the game tick.

`preview_plan` can run with `draw=false` and returns a page of independent placement
checks. It distinguishes geometry matches to buildings or ghosts, placeable entities,
blocked positions and positions it cannot verify. Tile work, snap-to-grid placement,
overlap between planned entities and settings on existing structures require separate
verification. The normal Factorio blueprint placement remains authoritative.

## Measurements

`start_circuit_measurement` samples the selected red or green wire once per game
tick. For a single belt, connect it to an otherwise unused wire and enable **Read
belt contents → Pulse**. The result gives per-item totals, the sampled window and
items per game minute. Belt scope requires a wire shared only by that belt and
poles, so signals from other devices cannot be mistaken for belt throughput.

Network scope samples the sum of every sender on the chosen wire. Use it with
devices that emit events as pulses. A held signal contributes its value on every
tick. `get_measurement` reads the result and `cancel_measurement` stops sampling
while preserving partial totals. Measurements run independently of walking,
building and other actions. A changed wire or lost source ends the measurement
with an explicit failure and the partial result.

## Compatibility boundaries

No entity-name whitelist is used. Special mechanics still need engine-aware operations:
tiles and composite layouts use blueprints; equipment, vehicles, space-platform
operations, train interrupts and mod-specific features may need the advanced tool or
new dedicated tools. Absence of a whitelist is not universal support for every mechanic.
