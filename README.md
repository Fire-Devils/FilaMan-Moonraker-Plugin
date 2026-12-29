# FilaMan Moonraker Driver Plugin

Driver plugin for FilaMan that forwards spool assignments to Moonraker's
`filaman` component.

## Features

- Set active spool in Moonraker via `/server/filaman/spool_id`
- Auto-discover toolheads from Moonraker printer objects
- Auto-discover tray/AMS slots when Moonraker exposes AFC/MMU data
- If Moonraker exposes no tray data, no tray slots are created
- Provide slot state in driver health for the existing spool assignment UI
- Report the active toolhead to FilaMan; from the matching FilaMan version the Slot View highlights it
- Optional macro execution per slot (`tray_macros` mode)
- Supports `assign_pending_spool()` for FilaMan auto-assign flows

## Files

- `moonraker_filaman/plugin.json`
- `moonraker_filaman/driver.py`

## Installation

1. Zip the folder `moonraker_filaman`.
2. Upload/install the zip in FilaMan plugin manager.
3. Create or edit a printer using driver key `moonraker_filaman`.
4. Install the Moonraker `filaman` component. Download `filaman.py` from the
   [FilaMan-Moonraker-Komponente](https://github.com/Fire-Devils/FilaMan-Moonraker-Komponente)
   repository and place it in `~/printer_data/config/moonraker/extras/filaman.py`, then restart
   Moonraker. The direct raw link is:
   `https://github.com/Fire-Devils/FilaMan-Moonraker-Komponente/raw/main/filaman.py`

## Driver Config

```json
{
  "moonraker_url": "http://192.168.1.20:7125",
  "api_key": "",
  "mode": "toolhead_only",
  "request_timeout_seconds": 10,
  "slot_count": 1,
  "slot_targets": [
    {
      "slot_index": "0-0",
      "slot_name": "Toolhead 1",
      "slot_kind": "toolhead",
      "assign_gcode": "SET_TRAY_SPOOL TRAY=1 SPOOL={spool_id}"
    }
  ]
}
```

## Modes

- `toolhead_only` (default):
  - Assign action sets active spool in Moonraker only.
  - Slots are discovered from Moonraker (toolheads and available trays).
- `tray_macros`:
  - Assign action also runs `assign_gcode` for matching `slot_index`.

## Slot discovery

- Toolheads are discovered from Moonraker printer objects (`extruder`, `extruder1`, ...).
- Tray slots are discovered only when Moonraker exposes AFC/MMU objects or config.
- An MMU that is only visible in status queries (Anycubic ACE Pro with Rinkhals, which leaves
  `mmu` out of `/printer/objects/list`) is found by querying it; `mmu.num_gates` gives the number
  of tray slots. Once seen, the trays stay while the unit is switched off or a query fails.
- If no tray-related objects are present, only toolhead slots are shown.
- `slot_targets` overrides auto-discovery (manual mode).

### Usage follows the active gate

All gates of an MMU feed one extruder, so with an `mmu` status object the driver sets Moonraker's
active spool to the spool in the selected gate's tray (no spool for an empty tray). Assigning a
spool to another tray does not change the active spool. While no gate or the bypass is selected,
the active spool is left as it is. A spool in a tray is never shown on the toolhead as well.

The selected gate is `mmu.gate`. Where the printer also has a `filament_hub` object (Rinkhals,
which can report `mmu.gate` as `-1` while printing), `filament_hub.current_filament` is used
instead.

The gate is polled every 5 s, so filament used between a gate change and the next poll is booked
to the previous spool. Confirmed on a Kobra 3 with an ACE (Rinkhals), including a four-colour print.

## Standalone AFC (toolchangers)

Printers running Armored Turtle AFC in standalone/toolchanger mode (e.g. the
Flashforge Creator 5 Pro with OpenCreator) expose one `AFC_lane <name>` per
toolhead. These lanes are not extra trays: each is matched to its toolhead via
the lane's `extruder` field and that `AFC_extruder`'s `extruder_name`
(`extruder0` → Klipper `extruder`).

With `afc_sync` (default `true`), assigning a spool to such a toolhead also runs
`SET_COLOR`, `SET_MATERIAL` and `SET_WEIGHT` (remaining weight in grams) for its
lane, so AFC's own view matches FilaMan. AFC has no reset command, so removing a
spool leaves the lane unchanged. Lane sync is not available when `slot_targets`
is set.

## Auto-assign confirmation

When FilaMan arms a pending spool (e.g. after weighing a tagged spool on the scale), the driver
waits for the printer to confirm where that spool went.

- `auto_assign_confirm`
  - `sensor` (default) — wait for filament to appear. Two sources are watched: the toolhead
    filament sensor, and the per-slot presence reported by an AMS/MMU. The slot source is the
    useful one on a multi-slot machine: inserting a spool into a slot never reaches the toolhead
    sensor, and the slot that goes empty → present *identifies itself*, so the spool binds to the
    slot it was physically put in — no loading to the nozzle needed.
  - `immediate` — assign as soon as the spool is armed.
  - `off` — no pending auto-assign.
- `sensor_timeout_seconds` (default `300`) — how long a pending waits before it is dropped. A
  caller-supplied timeout is honoured when it is *longer*; this value is a floor, because a real
  spool change (heat up, unload, insert) outlasts a device-level auto-assign window.

One weighing arms every printer, across plugins, and the first confirmation wins the spool. An
`immediate` printer confirms the moment it is armed, so next to other printers it takes the
weighing before a spool can be inserted there. Use `sensor` when you run more than one printer.

On a printer that has tray slots, a toolhead-sensor edge alone never completes an assignment: a
toolhead-wide signal cannot say which tray the spool came from, so the pending is kept until a
slot sensor names one, or until it times out. The timeout is logged at warning level.

### Slot presence source

Autodetected from `/printer/objects/list`, or `mmu` / `gate_status` when `mmu` only answers
status queries. Set these only to override it — and if you set the
object by hand you must set the path too, since detection fills in the pair or neither.

| System | Object | Path | Values |
|---|---|---|---|
| QIDI BOX | `multi_color_controller` | `slots.states` | dict; `0` empty, `1` present, `2` loaded |
| Happy Hare | `mmu` | `gate_status` | list; `-1` unknown, `0` empty, `1`/`2` available <sup>†</sup> |
| AFC | `AFC_stepper <lane>`, one object per lane | `prep` | boolean |

<sup>†</sup> Happy Hare only tracks physical insertion when pre-gate/gate sensors are fitted. Without
them `gate_status` is updated by command (`MMU_CHECK_GATE`, gate map edits) rather than by putting
a spool in, so confirmation-by-insertion will not fire — use `immediate`, or assign by hand.

- `slot_sensor_object` — a single object, or a list of objects when there is one per slot. Names
  are matched case-insensitively against the printer's object list; as an override, give the full
  name of each object (no wildcards).
- `slot_sensor_states_path` — dotted path to the presence data inside the object.
- `slot_sensor_per_slot` — set when the list is one object per slot rather than one object
  mapping all of them. Autodetection sets it for you.

A slot counts as occupied when its value is a `true` boolean or a number **greater than zero**.
Plain truthiness is deliberately not used: Happy Hare reports `-1` for *unknown*, which would
otherwise read as occupied. A value in any other shape (a string, say) drops that slot from the
map entirely rather than reporting it empty, so it can never produce a false insertion. A slot that
turns unknown (`-1`) for a while keeps its last known value, so the change that follows is still seen.

Slots are identified by number: the trailing digits of a key (`slot2` → `2`), the position in a
list, or the position in the object list when there is one object per lane. AFC lanes are commonly
named `lane1`…`lane4` while the trays they map to are indexed from zero, which is why the lane
*name* is not used for this.

**The number has to match a tray slot that this driver knows about**, otherwise the spool is not
assigned — deliberately, since guessing writes a wrong spool→slot binding that nothing later
corrects. Tray slots come from AFC/MMU objects, from `slot_targets`, or from `slot_count`. An AMS
that exposes neither AFC nor MMU objects — a QIDI BOX, for one — is invisible to discovery, so set
`slot_count` (or `slot_targets`) to the number of slots it has, or confirmation will refuse and
say so in the log.

### Diagnostics

Slot-sensor state is reported in the driver health payload (`slot_sensor_objects`,
`slot_sensor_states_path`, `slot_sensor_autodetected`, `slot_sensor_present`). A misconfigured
object or path warns once rather than every poll.

FilaMan System 1.2.39 and newer distinguish a printer-wide active spool from per-slot assignments,
so the driver reports `active_spool_id` for both single-slot and tray printers. Update FilaMan System
before using this driver with tray slots: older releases could record that value against the first
slot and overwrite its real assignment.

## Placeholders for `assign_gcode`

- `{spool_id}`
- `{slot_index}`
- `{ams_id}`
- `{tray_id}`
- `{material_type}`
- `{color}`

## Requirements

- Moonraker must be reachable from FilaMan backend.
- Moonraker should have the `filaman` component enabled.
